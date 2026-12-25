"""List and verify private one-minute archive files for an individual replay import."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from functools import partial
from hashlib import md5
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock
import time
from uuid import uuid4

import requests

from volatility_lab.ingestion.capture_archive import (
    Capture,
    DRIVE_ID,
    DriveReader,
    DriveUnavailable,
    MAX_ARCHIVE_BYTES,
    SNAPSHOT_NAME,
    TOKEN_URI,
    drive_token,
)


FOLDER_ENV = {"primary": "CAPTURE_DRIVE_FOLDER_ID", "secondary": "SECONDARY_CAPTURE_DRIVE_FOLDER_ID"}


def day_string(value):
    day = date.fromisoformat(str(value))
    if day.isoformat() != str(value):
        raise ValueError("Expected an ISO session date")
    return day.isoformat()


def checked_capture(row):
    name = row["name"]
    if not SNAPSHOT_NAME.fullmatch(name) or not DRIVE_ID.fullmatch(row["id"]):
        raise ValueError("Invalid capture identity")
    day_string(name[:10])
    size = int(row["size"])
    if not 0 < size <= MAX_ARCHIVE_BYTES or not re.fullmatch("[0-9a-f]{32}", row.get("md5Checksum") or ""):
        raise ValueError(f"Invalid capture size or checksum for {name}")
    return Capture(name, row["id"], size, row["md5Checksum"])


class ReplayReader(DriveReader):
    def __init__(self, folder_id, token, renew=None):
        super().__init__(folder_id, token)
        self._renew = renew
        self._renew_at = time.monotonic() + 3000
        self._renew_lock = Lock()
        self._listed = {}

    def download(self, capture, destination):
        # Never trust an ID from a report or a previous job under the shared
        # Drive login. Bind the entire receipt to this reader's own listing.
        if capture not in self._listed.get(capture.name[:10], ()):
            raise ValueError("Capture outside the verified folder inventory")
        return super().download(capture, destination)

    def _response(self, file_id, params):
        # A catch-up can run longer than Google's one-hour access token. Only one
        # download worker should renew the token for a given folder.
        if self._renew and time.monotonic() >= self._renew_at:
            with self._renew_lock:
                if time.monotonic() >= self._renew_at:
                    self._token = self._renew()
                    self._renew_at = time.monotonic() + 3000
        return super()._response(file_id, params)

    def inventory(self, since, through):
        lower, upper = day_string(since), day_string(through)
        if upper < lower:
            raise ValueError("Invalid capture date window")
        # A failed or empty refresh invalidates earlier receipts in its window.
        for day in tuple(self._listed):
            if lower <= day <= upper:
                del self._listed[day]
        folder = self.verify_folder()
        params = {
            "q": f"'{self.folder_id}' in parents and trashed = false",
            "spaces": "drive",
            "corpora": "user",
            "includeItemsFromAllDrives": "true",
            "pageSize": 1000,
            "orderBy": "name desc",
            "fields": "nextPageToken,incompleteSearch,files(id,name,size,md5Checksum)",
        }
        if folder.get("driveId"):
            params.update(corpora="drive", driveId=folder["driveId"])
        seen, tokens, empty = {}, set(), set()
        while True:
            page = self._metadata("", params)
            if page.get("incompleteSearch") or not isinstance(page.get("files"), list):
                raise DriveUnavailable("Incomplete Drive listing")
            for row in page["files"]:
                name = row["name"]
                if not SNAPSHOT_NAME.fullmatch(name) or not lower <= name[:10] <= upper:
                    continue
                # Drive can leave an empty object after an interrupted upload.
                # Require independent agreement on zero length. Never download
                # it, count it as a minute or let it mask a real same-name file.
                if (row.get("size") in ("0", 0) and type(row["size"]) in (str, int)
                        and row.get("md5Checksum") == md5(b"", usedforsecurity=False).hexdigest()
                        and DRIVE_ID.fullmatch(row["id"])):
                    day_string(name[:10])
                    empty.add(name)
                    continue
                capture = checked_capture(row)
                previous = seen.get(name)
                if previous:
                    if (previous.size, previous.md5) != (capture.size, capture.md5):
                        raise ValueError(f"Conflicting Drive copies for {name}")
                    continue
                seen[name] = capture
            token = page.get("nextPageToken")
            # Drive's name sort is lexicographic. Older pages cannot contain a later session.
            if not token or any(
                SNAPSHOT_NAME.fullmatch(row["name"]) and row["name"][:10] < lower for row in page["files"]
            ):
                break
            if token in tokens:
                raise ValueError("Drive repeated an archive listing page")
            tokens.add(token)
            params["pageToken"] = token
        days = {}
        for name in sorted(empty):
            status = "separate nonempty copy listed" if name in seen else "no usable copy listed"
            print(f"::warning::Excluded empty capture {name} ({status})", flush=True)
        if empty and not seen:
            raise ValueError("Only empty captures in requested archive window")
        for name, c in sorted(seen.items()):
            days.setdefault(name[:10], []).append(dict(name=name, id=c.file_id, size=c.size, md5Checksum=c.md5))
        for day, rows in days.items():
            self._listed[day] = frozenset(checked_capture(row) for row in rows)
        return days


def existing_archive_token():
    from scripts.archive_access import grant, READ_SCOPE
    settings = grant("reader")
    data = {
        "grant_type": "refresh_token",
        **(settings or {
            "client_id": os.environ["DHAN_DRIVE_CLIENT_ID"].strip(),
            "client_secret": os.environ["DHAN_DRIVE_CLIENT_SECRET"].strip(),
            "refresh_token": os.environ["DHAN_DRIVE_REFRESH_TOKEN"].strip(),
        }),
    }
    if settings:
        data["scope"] = READ_SCOPE
    with requests.post(TOKEN_URI, data=data, timeout=(10, 30), allow_redirects=False) as response:
        if response.status_code != 200:
            raise DriveUnavailable(f"Existing Drive authorization failed (HTTP {response.status_code})")
        body = response.json()
        if settings and set(str(body.get("scope", "")).split()) != {READ_SCOPE}:
            raise DriveUnavailable("Unexpected archive reader scope")
        return body["access_token"]


@contextmanager
def session_sources(groups=("primary", "secondary")):
    readers = {}
    with TemporaryDirectory() as temp:
        for group in groups:
            if group not in FOLDER_ENV or group in readers:
                raise ValueError("Invalid archive group")
            directory = os.environ[FOLDER_ENV[group]]
            if group == "primary":
                renew = partial(drive_token, json.loads(os.environ["CAPTURE_DRIVE_READER_JSON"]), Path(temp))
            else:
                renew = existing_archive_token
            readers[group] = ReplayReader(directory, renew(), renew)
        yield readers


def fetch_captures(reader, day, target_dir, files=None):
    day = day_string(day)
    folder = Path(target_dir)
    folder.mkdir(parents=True, exist_ok=True)
    rows = reader.inventory(day, day).get(day, []) if files is None else files
    captures = sorted((checked_capture(row) for row in rows), key=lambda c: c.name)
    if len({c.name for c in captures}) != len(captures) or any(c.name[:10] != day for c in captures):
        raise ValueError("Duplicate capture or incorrect session")

    def fetch(c):
        dest = folder / c.name
        if dest.exists() and dest.stat().st_size == c.size:
            if md5(dest.read_bytes(), usedforsecurity=False).hexdigest() == c.md5:
                return dest
        part = dest.with_suffix("." + uuid4().hex + ".part")
        for attempt in range(3):
            try:
                reader.download(c, part)
                part.replace(dest)
                return dest
            except DriveUnavailable:
                if attempt == 2:
                    raise
                time.sleep(2**attempt)
            finally:
                part.unlink(missing_ok=True)

    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(fetch, captures))
