"""Constrain the three backup writers independently of the Drive OAuth grant."""
from copy import deepcopy
import re

from scripts.archive_identity import PINS, allowed_type, permission_pin
from scripts.dhan_options_downloader import DriveMirror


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
