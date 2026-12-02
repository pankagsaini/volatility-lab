"""Read verified Upstox captures from the private Drive archive."""
import base64
from contextlib import contextmanager
from dataclasses import dataclass
import gzip
import hashlib
import io
import json
import re
import subprocess
import time

import requests

from volatility_lab.ingestion.google_archive_sync import validate_report

DRIVE_FILES = "https://www.googleapis.com/drive/v3/files"
DRIVE_ID = re.compile(r"[A-Za-z0-9_-]+")
MAX_ARCHIVE_BYTES = 20_000_000


class DriveUnavailable(RuntimeError):
    """A transport or authorization failure before capture integrity can be assessed."""


@dataclass(frozen=True)
class Capture:
    name: str
    file_id: str
    size: int | None = None
    md5: str | None = None


CAPTURE = re.compile(r"(\d{4}-\d{2}-\d{2})_snapshot_(\d{6})_complete\.json\.gz")
SNAPSHOT_NAME = re.compile(r"(\d{4}-\d{2}-\d{2})_snapshot_([01]\d|2[0-3])([0-5]\d)[0-5]\d_(complete|partial)\.json\.gz")
TOKEN_URI = "https://oauth2.googleapis.com/token"
SCOPE = "https://www.googleapis.com/auth/drive.readonly"


def compact(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def base64url(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=")


def drive_token(credential, private):
    if (credential.get("type") != "service_account" or credential.get("token_uri") != TOKEN_URI
            or not credential["client_email"].endswith(".gserviceaccount.com")):
        raise ValueError("Invalid Drive reader configuration")
    issued = int(time.time())
    header = {"alg": "RS256", "typ": "JWT", "kid": credential["private_key_id"]}
    claims = {"iss": credential["client_email"], "scope": SCOPE, "aud": TOKEN_URI,
              "iat": issued, "exp": issued + 3600}
    unsigned = base64url(compact(header)) + b"." + base64url(compact(claims))
    key_file = private / "reader.pem"
    try:
        key_file.write_bytes(credential["private_key"].encode())
        signature = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key_file)],
                                   input=unsigned, capture_output=True, check=True, timeout=20).stdout
    finally:
        key_file.unlink(missing_ok=True)
    with requests.post(TOKEN_URI, data={
        "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
        "assertion": (unsigned + b"." + base64url(signature)).decode("ascii"),
    }, timeout=(10, 30), allow_redirects=False) as response:
        if response.status_code != 200:
            raise DriveUnavailable("Drive reader authentication failed")
        return response.json()["access_token"]



class DriveReader:
    def __init__(self, folder_id: str, token: str):
        if not DRIVE_ID.fullmatch(folder_id) or not token or any(c.isspace() for c in token):
            raise ValueError("A Drive folder ID and access token are required")
        self.folder_id = folder_id
        self._token = token

    @contextmanager
    def _response(self, file_id, params):
        url = f"{DRIVE_FILES}/{file_id}" if file_id else DRIVE_FILES
        try:
            with requests.get(
                url, params={**params, "supportsAllDrives": "true"},
                headers={"Authorization": f"Bearer {self._token}", "Accept-Encoding": "identity"},
                stream=True, timeout=(10, 45), allow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise DriveUnavailable(f"Drive read failed (HTTP {response.status_code})")
                yield response
        except requests.RequestException:
            raise DriveUnavailable("Drive read interrupted") from None

    def _metadata(self, file_id, params):
        body = io.BytesIO()
        with self._response(file_id, params) as response:
            for chunk in response.iter_content(64 * 1024):
                if body.tell() + len(chunk) > 2_000_000:
                    raise RuntimeError("Drive metadata exceeds the page limit")
                body.write(chunk)
        result = json.loads(body.getvalue())
        if not isinstance(result, dict):
            raise RuntimeError("Invalid Drive metadata")
        return result

    def verify_folder(self):
        folder = self._metadata(self.folder_id, {"fields": "id,mimeType,trashed,capabilities(canListChildren),driveId"})
        if (folder.get("id") != self.folder_id or folder.get("mimeType") != "application/vnd.google-apps.folder"
                or folder.get("trashed") is not False or folder.get("capabilities", {}).get("canListChildren") is not True):
            raise RuntimeError("Drive archive folder is unavailable")
        return folder

    def list_captures(self, start_date, cursor=""):
        folder = self.verify_folder()
        params = {
            "q": f"'{self.folder_id}' in parents and trashed = false",
            "spaces": "drive", "corpora": "user", "includeItemsFromAllDrives": "true", "pageSize": 1000,
            "fields": "nextPageToken,incompleteSearch,files(id,name,size,md5Checksum)",
        }
        if folder.get("driveId"):
            params.update(corpora="drive", driveId=folder["driveId"])
        tokens = set()
        while True:
            page = self._metadata("", params)
            if page.get("incompleteSearch") or not isinstance(page.get("files"), list):
                raise RuntimeError("Incomplete Drive archive listing")
            for row in page["files"]:
                name = row["name"]
                if SNAPSHOT_NAME.fullmatch(name) and name[:10] >= start_date and name > cursor:
                    if not DRIVE_ID.fullmatch(row["id"]):
                        raise ValueError("Invalid Drive capture ID")
                    yield Capture(name, row["id"], int(row["size"]), row.get("md5Checksum"))
            token = page.get("nextPageToken")
            if not token:
                return
            if token in tokens:
                raise RuntimeError("Drive archive repeated a page token")
            tokens.add(token)
            params["pageToken"] = token

    def download(self, capture, destination):
        if not DRIVE_ID.fullmatch(capture.file_id):
            raise ValueError("Invalid Drive capture ID")
        if capture.size is not None and capture.size > MAX_ARCHIVE_BYTES:
            raise ValueError("Compressed capture exceeds the archive limit")
        digest = hashlib.md5(usedforsecurity=False)  # Drive's checksum for binary files.
        with self._response(capture.file_id, {"alt": "media"}) as response, destination.open("xb") as stream:
            for chunk in response.iter_content(64 * 1024):
                if stream.tell() + len(chunk) > MAX_ARCHIVE_BYTES:
                    raise ValueError("Compressed capture exceeds the archive limit")
                stream.write(chunk)
                digest.update(chunk)
            if ((capture.size is not None and stream.tell() != capture.size)
                    or (capture.md5 and digest.hexdigest() != capture.md5)):
                raise RuntimeError("Drive capture changed or transfer was incomplete")


def read_report(path, *, historical=False):
    if path.stat().st_size > 20_000_000:
        raise ValueError("Compressed capture exceeds the archive limit")
    with gzip.open(path, "rb") as fp:
        body = fp.read(40_000_001)
    if len(body) > 40_000_000:
        raise ValueError("Decompressed capture exceeds the archive limit")
    report = validate_report(json.loads(body), historical=historical)
    if report.get("mode") != "snapshot" or report.get("day") != path.name[:10]:
        raise ValueError("Capture identity mismatch")
    return report, hashlib.sha256(body).hexdigest()  # Hash of uncompressed JSON bytes.
