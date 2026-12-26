"""Constrain the three backup writers independently of the Drive OAuth grant."""
from copy import deepcopy
from datetime import date
import hashlib
import json
import re

from scripts.dhan_options_downloader import DriveMirror

# Digests bind the staging parent, exact folder name and ID, and the two
# verified users' permission IDs and roles. No email addresses or grant data.
PINS = {
    "publication-checkpoints-v1": "aeaebf7e0882534c968761ccbf47152f9ee8358d3d801da59f026ce245d26a6a",
    "upstox-eod-recovery": "b4bc6041947fb97236078e341af94368a9e9b8ef625240449b8f791371f55951",
    "upstox-gap-candles": "7538ff0a7cf0c0df417e194837a760169ac403ab04689ed6deba1eda05717d9c"
}
SYMBOL = r"(?:NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)"
DAY = r"(\d{4}-\d{2}-\d{2})"
NAMES = {
    "upstox-gap-candles": rf"{SYMBOL}-{DAY}\.json\.gz",
    "publication-checkpoints-v1": r"publication-[0-6]\.json\.gz",
    "upstox-eod-recovery": rf"{DAY}-(?:report|{SYMBOL}(?:-verified|-desk)?)-[0-9a-f]{{64}}\.json\.gz",
}


def allowed_type(folder, name):
    if folder == "upstox-gap-candles" and name == "settled.json":
        return "application/json"
    match = re.fullmatch(NAMES[folder], name)
    if not match or (match.groups() and date.fromisoformat(match[1]).isoformat() != match[1]):
        raise ValueError("Unknown backup file")
    return "application/gzip"


def permission_pin(stage, name, folder, item, parent):
    permissions = item["permissions"]
    if (item["parents"] != [parent] or item["trashed"] is not False
            or item["capabilities"]["canEdit"] is not True
            or any(p["type"] != "user" or p.get("deleted") for p in permissions)
            or sorted(p["role"] for p in permissions) != ["owner", "writer"]):
        raise ValueError("Unapproved backup permissions or location")
    acl = sorted((p["id"], p["role"]) for p in permissions)
    return hashlib.sha256(json.dumps([stage, name, folder, acl], separators=(",", ":")).encode()).hexdigest()


class GuardedArchive(DriveMirror):
    """Use the existing verified transfers, never discover or create arbitrary folders."""

    ITEM_FIELDS = DriveMirror.ITEM_FIELDS + ",modifiedTime,capabilities(canEdit),permissions(id,type,role,deleted)"

    def __init__(self, staging_folder_id, local_root, creds, *, history_name):
        from googleapiclient.discovery import build

        self.staging_id = staging_folder_id
        self.local_root = local_root
        self.history_name = history_name
        self.unused_file_ids = []
        self.service = build("drive", "v3", credentials=creds, cache_discovery=False)
        self.history_id = self._ensure_folder(self.staging_id, history_name)
        self._verified = None

    def _query(self, parent, suffix=""):
        if not re.fullmatch(r"[A-Za-z0-9_-]{10,200}", parent):
            raise ValueError("Invalid backup parent")
        token, seen = None, set()
        while True:
            page = self.service.files().list(
                q=f"'{parent}' in parents and trashed = false{suffix}",
                fields=f"nextPageToken,incompleteSearch,files({self.ITEM_FIELDS})",
                pageSize=1000, pageToken=token,
            ).execute(num_retries=3)
            token = page.get("nextPageToken")
            if page.get("incompleteSearch") or token in seen:
                raise ValueError("Incomplete backup inventory")
            yield from page["files"]
            if not token:
                return
            seen.add(token)

    def _ensure_folder(self, parent_id, name):
        if parent_id != self.staging_id or name not in PINS or name != self.history_name:
            raise ValueError("Unknown backup destination")
        folder, = self._query(parent_id, f" and name = '{name}'")
        if (folder["name"] != name or folder["mimeType"] != self.FOLDER_MIME
                or permission_pin(parent_id, name, folder["id"], folder, parent_id) != PINS[name]):
            raise ValueError("Backup folder or sharing changed")
        return folder["id"]

    def _check_file(self, item):
        folder, name = self.history_id, self.history_name
        if (item["mimeType"] != allowed_type(name, item["name"])
                or permission_pin(self.staging_id, name, folder, item, folder) != PINS[name]
                or not re.fullmatch(r"[0-9a-f]{32}", item["md5Checksum"]) or int(item["size"]) <= 0):
            raise ValueError("Unverified backup file")

    def _list_children(self, parent_id):
        if parent_id != self.history_id:
            raise ValueError("Wrong backup folder")
        self._verified = None
        items, ids = {}, set()
        for item in self._query(parent_id):
            self._check_file(item)
            if item["name"] in items or item["id"] in ids:
                raise ValueError("Duplicate backup item")
            items[item["name"]] = item
            ids.add(item["id"])
        self._verified = deepcopy(items)
        return items

    def _local(self, path):
        if (path.is_symlink() or path.parent.is_symlink()
                or not path.resolve().is_relative_to(self.local_root.resolve())):
            raise ValueError("Unexpected backup path")

    def _download_file(self, file_id, dest):
        self._local(dest)
        if self._verified is None or not any(item["id"] == file_id for item in self._verified.values()):
            raise ValueError("Unverified backup source")
        super()._download_file(file_id, dest)

    def _upload_file(self, parent_id, local_path, mime_type, *, children):
        name = local_path.name
        self._local(local_path)
        if (self._verified is None or parent_id != self.history_id or mime_type != allowed_type(self.history_name, name)
                or children.get(name) != self._verified.get(name)
                or (self.history_name == "upstox-eod-recovery" and name in self._verified)):
            raise ValueError("Unexpected backup destination or stale file")
        item = super()._upload_file(parent_id, local_path, mime_type, children=self._verified)
        self._check_file(item)
        self._verified[name] = deepcopy(item)
        return item
