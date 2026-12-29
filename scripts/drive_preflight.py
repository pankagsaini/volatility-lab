"""Check Google-issued scopes and existing folder visibility without writing to Drive.

Run in isolation on the protected release branch. Only fixed result categories
reach the log. Never log provider replies, access strings, IDs or file names.
"""
import json
import os
import re
import ssl
import sys
from http.client import HTTPSConnection
from pathlib import Path
from urllib.parse import urlencode

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts.archive_identity import PINS, permission_pin

DRIVE = "https://www.googleapis.com/auth/drive."
FIELDS = ("client_id", "client_secret", "refresh_token")
FOLDER = "application/vnd.google-apps.folder"


class FolderInvisible(Exception):
    """Drive could not find a requested item with this grant."""


class ScopeRefused(Exception):
    """Google rejected the requested temporary scope."""


class TokenRefused(Exception):
    """The existing authorization did not issue a temporary credential."""


def request(host, path, *, fields=None, access=None):
    if (fields is None) == (access is None):
        raise ValueError("Invalid request")
    if fields is not None:
        if (host, path) != ("oauth2.googleapis.com", "/token"):
            raise ValueError("Token destination")
        method, headers, body = "POST", {"Content-Type":"application/x-www-form-urlencoded"}, urlencode(fields)
    else:
        if host != "www.googleapis.com" or not path.startswith("/drive/v3/files"):
            raise ValueError("Unexpected metadata endpoint")
        method, headers, body = "GET", {"Authorization":"Bearer " + access}, None
    conn = HTTPSConnection(host, timeout=15, context=ssl.create_default_context())
    try:
        conn.request(method, path, body, headers)
        reply = conn.getresponse()
        if fields is not None and reply.status in (400, 401, 403):
            # Keep provider replies private. Report only a fixed category.
            if json.loads(reply.read(8192)).get("error") == "invalid_scope":
                raise ScopeRefused
            raise TokenRefused
        if fields is None and reply.status == 404:
            # Only accept the provider's file-not-found response. A generic
            # proxy error, a timeout, a rate limit or a 403 is inconclusive.
            error = json.loads(reply.read(8192)).get("error", {})
            if error.get("code") == 404 and any(
                    e.get("reason") == "notFound" for e in error.get("errors", [])):
                raise FolderInvisible
        if reply.status != 200:
            raise ValueError("Request rejected")
        data = reply.read(65537)
        if len(data) > 65536:
            raise ValueError("Unexpected response")
        return json.loads(data)
    finally:
        conn.close()


def settings(env):
    roles = [env.get("VL_ARCHIVE_" + r) for r in ("READER", "WRITER")]
    legacy = {k: env.get("DHAN_DRIVE_" + k.upper(), "").strip() for k in FIELDS}
    if env.get("VL_DRIVE_MODE", "") in ("", "legacy"):
        if any(roles) or not all(legacy.values()):
            raise ValueError("No unambiguous source")
        return legacy, legacy
    if env["VL_DRIVE_MODE"] != "isolated" or any(legacy.values()) or not all(roles):
        raise ValueError("No unambiguous source")
    result = []
    for role, raw in zip(("reader", "writer"), roles):
        value = json.loads(raw)
        keys = {k:value[k].strip() for k in FIELDS}
        if value.get("role") != role or not all(keys.values()):
            raise ValueError("Unexpected role")
        result.append(keys)
    if result[0]["refresh_token"] == result[1]["refresh_token"]:
        raise ValueError("Reused grant")
    return result


def check(scope, credentials, env):
    try:
        grant = request("oauth2.googleapis.com", "/token", fields={
            **credentials, "grant_type":"refresh_token", "scope":scope})
    except ScopeRefused:
        return "scope-refused"
    except TokenRefused:
        return "authorization-refused"
    except Exception:
        return "authorization-unavailable"
    if (grant.get("scope") != scope or grant.get("token_type") != "Bearer"
            or not isinstance(grant.get("access_token"), str) or not grant["access_token"]):
        return "scope-unconfirmed"

    def metadata(folder, name=None):
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", folder):
            raise ValueError("Invalid folder")
        if name is None:
            route = "/" + folder + "?fields=id,mimeType,trashed,capabilities(canListChildren)"
        else:
            query = f"'{folder}' in parents and trashed=false and name='{name}'"
            fields = ("incompleteSearch,nextPageToken,files(id,name,mimeType,parents,trashed,"
                      "capabilities(canEdit,canListChildren),permissions(id,type,role,deleted))")
            route = "?" + urlencode(dict(q=query, pageSize=2, fields=fields))
        row = request("www.googleapis.com", "/drive/v3/files"+route, access=grant["access_token"])
        if name is None:
            if (row["id"] != folder or row["mimeType"] != FOLDER or row["trashed"] is not False
                    or row["capabilities"]["canListChildren"] is not True):
                raise ValueError("Folder unavailable")
        else:
            if row.get("incompleteSearch") is not False or row.get("nextPageToken"):
                raise ValueError("Incomplete search")
            item, = row["files"]
            if (item["name"] != name or item["mimeType"] != FOLDER
                    or item["capabilities"]["canListChildren"] is not True
                    or permission_pin(folder, name, item["id"], item, folder,
                                      writing=scope == DRIVE + "file") != PINS[name]):
                raise ValueError("Unexpected backup folder or access")

    root = env["DHAN_STAGING_FOLDER_ID"]
    if scope == DRIVE + "readonly":
        metadata(env["SECONDARY_CAPTURE_DRIVE_FOLDER_ID"])
        metadata(env["VL_D1_ARCHIVE_FOLDER"])
    else:
        metadata(root, "publication-checkpoints-v1")
        metadata(root, "upstox-gap-candles")
    metadata(root, "upstox-eod-recovery")
    if scope == DRIVE + "file":
        # The reader must see this exact archive, but a backup writer must
        # not see the raw minute collector. The combined result requires both.
        for key in ("SECONDARY_CAPTURE_DRIVE_FOLDER_ID", "VL_D1_ARCHIVE_FOLDER"):
            try:
                metadata(env[key])
            except FolderInvisible:
                continue
            return "writer-sees-capture-folder"
        return "scope-folders-and-exclusion-verified"
    return "scope-and-folders-verified"


def main(env):
    try:
        grants = settings(env)
    except Exception:
        print("Credential routing could not be verified.")
        return 1
    # A copied ID would test one folder twice and leave the other untested.
    roots = [env.get(k) for k in ("SECONDARY_CAPTURE_DRIVE_FOLDER_ID", "VL_D1_ARCHIVE_FOLDER",
                                   "DHAN_STAGING_FOLDER_ID")]
    if not all(isinstance(k, str) and re.fullmatch(r"[A-Za-z0-9_-]{10,200}", k) for k in roots) or len(set(roots)) != 3:
        print("Distinct archive destinations could not be verified.")
        return 1
    ok = True
    for i, suffix in enumerate(("readonly", "file")):
        try:
            outcome = check(DRIVE + suffix, grants[i], env)
        except Exception:
            outcome = "folder-check-unavailable"
        print(("Reader", "Writer")[i], outcome)
        ok &= outcome == ("scope-and-folders-verified" if i == 0 else "scope-folders-and-exclusion-verified")
    return int(not ok)


if __name__ == "__main__":
    sys.exit(main(os.environ))
