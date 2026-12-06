"""Build private replay packs from checksum-receipted option windows on the historical Drive."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory
from time import sleep

import dhan_options_downloader as dhan
from dhan_secondary_backfill import HISTORY, verify_destination

DEST = "verified-rolling-replay-v1"
PRIMARY = f"history-v1_{dhan.START}_{dhan.END}"
SYMBOLS = ("NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY")
BUILDER = Path(__file__).with_name("build_rolling_drive_pack.cjs")
OPTION = re.compile(r"(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})\.zip")


def digest(path, algorithm):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, algorithm).hexdigest()


def accepted(name, item, receipt, primary):
    match = OPTION.fullmatch(name)
    if not match or match[2] >= match[3] or (match[1] in SYMBOLS[:2]) != primary:
        return False
    if not re.fullmatch("[a-f0-9]{32}", item.get("md5Checksum", "")):
        return False
    if primary:
        return bool(re.fullmatch("[a-f0-9]{64}", receipt.get("sha256", "")) and not receipt.get("corrupt_members"))
    return receipt.get("md5") == item["md5Checksum"] and int(item["size"]) == receipt.get("bytes")


def drive_retry(operation):
    from googleapiclient.errors import HttpError

    for attempt in range(5):
        try:
            return operation()
        except HttpError as error:
            details = error.error_details if isinstance(error.error_details, list) else []
            transient = error.resp.status in (429, 500, 502, 503, 504) or (
                error.resp.status == 403 and any(isinstance(detail, dict) and detail.get("reason") in
                    {"rateLimitExceeded", "userRateLimitExceeded"} for detail in details))
            if not transient or attempt == 4:
                raise
            sleep(60 * (attempt + 1))


def sync(root, credentials, temp, *, mount=None, limit=None):
    drive_retry(lambda: verify_destination(credentials, root))
    mirror = drive_retry(lambda: dhan.DriveMirror(root, temp, credentials, history_name=DEST))
    dest = mirror.history_id
    folder_ids = {"": root, DEST: dest}
    listings = {}

    def children(folder):
        if folder not in folder_ids:
            parent, _, name = folder.rpartition("/")
            folder_ids[folder] = children(parent)[name]["id"]
        if folder not in listings:
            listings[folder] = drive_retry(lambda: mirror._list_children(folder_ids[folder]))
        return listings[folder]

    def fetch(folder, name):
        item = children(folder)[name]
        if mount is not None and folder != DEST:
            path = mount / folder / name
        else:
            path = temp / name
            drive_retry(lambda: mirror._download_file(item["id"], path))
        if digest(path, "md5") != item.get("md5Checksum"):
            raise ValueError(f"Drive checksum mismatch for {name}")
        return path

    def read(folder, name):
        return json.loads(fetch(folder, name).read_bytes())

    def upload(path, mime):
        existing = children(DEST)
        def send():
            try:
                return mirror._upload_file(dest, path, mime, children=existing)
            except Exception:
                # Re-read IDs before retrying a create whose response may have been lost.
                existing.update(drive_retry(lambda: mirror._list_children(dest)))
                raise

        item = drive_retry(send)
        existing[path.name] = item
        return item

    state = read(DEST, "catalog.json") if "catalog.json" in children(DEST) else {
        "schema": 1, "windows": {}, "closes": {}, "closeSources": {}
    }
    if state.get("schema") != 1:
        raise ValueError("Unexpected replay catalogue schema")

    def publish():
        path = temp / "catalog.json"
        dhan.write_atomic(path, json.dumps(state, separators=(",", ":"), allow_nan=False).encode())
        upload(path, "application/json")

    changed = False
    for primary, folder in [(True, "index-candles-1m"), (False, HISTORY + "/index-candles-1m")]:
        receipts = read(folder, "verification.json" if primary else "spot-coverage.json")
        for sym in SYMBOLS[:2] if primary else SYMBOLS[2:]:
            receipt = receipts.get(sym, {})
            name = receipt.get("file", "")
            if not re.fullmatch(sym + r"_[a-zA-Z0-9_-]+\.csv\.zip", name) or name not in children(folder):
                continue
            signature = receipt.get("sha256" if primary else "md5")
            md5 = children(folder)[name]["md5Checksum"]
            if not signature or (not primary and md5 != signature):
                raise ValueError(f"Unverified underlying ZIP for {sym}")
            if state["closeSources"].get(sym) == [signature, md5]:
                continue
            path = fetch(folder, name)
            if primary and digest(path, "sha256") != signature:
                raise ValueError(f"Underlying SHA-256 mismatch for {sym}")
            state["closes"][sym] = json.loads(subprocess.check_output(["node", str(BUILDER), "closes", str(path)]))
            state["closeSources"][sym] = [signature, md5]
            changed = True

    verified = {}
    for primary, folder in [(True, PRIMARY), (False, HISTORY)]:
        receipts = read("", "offline-integrity-summary.json") if primary else read(folder, "progress.json")
        for name, raw in children(folder).items():
            receipt = receipts.get(name, {})
            if accepted(name, raw, receipt, primary):
                verified[name] = (folder, raw["md5Checksum"], receipt.get("sha256") if primary else None)
    old = state["windows"]
    for name in list(old):
        if name not in verified or old[name]["revision"] != verified[name][1] or old[name].get("sourceSha") != verified[name][2]:
            del old[name]
            changed = True
    if changed:
        publish()
    outstanding = [n for n in verified if n not in old or any(
        children(DEST).get(pack["name"], {}).get("md5Checksum") != pack["md5"] for pack in old[n]["cycles"].values())]
    # Publish a recent window for each index before filling earlier history.
    groups = [sorted((n for n in outstanding if n.startswith(sym + "_")), reverse=True) for sym in SYMBOLS]
    ordered = [g[i] for i in range(max(map(len, groups))) for g in groups if i < len(g)]
    for name in ordered[:limit]:
        folder, md5, sha = verified[name]
        path = fetch(folder, name)
        if sha and digest(path, "sha256") != sha:
            raise ValueError(f"Audited option SHA-256 mismatch for {name}")
        with TemporaryDirectory(dir=temp) as scratch:
            out = Path(scratch)
            info = json.loads(subprocess.check_output(["node", str(BUILDER), "pack", str(path), str(out)]))
            entry = dict(name=name, symbol=name.split("_")[0], revision=md5, sourceSha=sha,
                         first=info["first"], last=info["last"], cycles={})
            for cycle in info["cycles"]:
                pack = out / (cycle + ".zip")
                sha256 = digest(pack, "sha256")
                pack = pack.rename(out / f"{name[:-4]}_{cycle}_{sha256}.zip")
                item = upload(pack, "application/zip")
                entry["cycles"][cycle] = dict(id=item["id"], name=pack.name, sha256=sha256, md5=item["md5Checksum"])
            old[name] = entry
            publish()
            print("Verified rolling replay", name, flush=True)
        if mount is None:
            path.unlink()
    print("Ready windows", {s: sum(e["symbol"] == s for e in old.values()) for s in SYMBOLS}, flush=True)


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        sync(os.environ["DHAN_STAGING_FOLDER_ID"], dhan.drive_credentials(), Path(directory))
