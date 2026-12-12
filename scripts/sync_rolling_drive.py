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


def valid_digest(value, length):
    return isinstance(value, str) and len(value) == length and bool(re.fullmatch("[a-f0-9]+", value))


def accepted(name, item, receipt, primary):
    match = OPTION.fullmatch(name)
    if not match or match[2] >= match[3] or (match[1] in SYMBOLS[:2]) != primary or not isinstance(receipt, dict):
        return False
    if not valid_digest(item.get("md5Checksum"), 32):
        return False
    if primary:
        return valid_digest(receipt.get("sha256"), 64) and receipt.get("corrupt_members") == {}
    size = receipt.get("bytes")
    return (receipt.get("md5") == item["md5Checksum"] and type(size) is int and size > 0
            and str(size) == str(item.get("size")))


def close_source(symbol, receipt, files, primary):
    """A missing receipt must revoke the previous close series, even when the option ZIP is unchanged."""
    if not isinstance(receipt, dict):
        raise ValueError("Missing underlying verification")
    name = receipt.get("file")
    if not isinstance(name, str) or not re.fullmatch(symbol + r"_[a-zA-Z0-9_-]+\.csv\.zip", name) or name not in files:
        raise ValueError("Missing verified underlying ZIP")
    md5 = files[name].get("md5Checksum")
    signature = receipt.get("sha256" if primary else "md5")
    if not valid_digest(md5, 32) or not valid_digest(signature, 64 if primary else 32):
        raise ValueError("Missing underlying checksum")
    if not primary and signature != md5:
        raise ValueError("Underlying MD5 mismatch")
    return name, [signature, md5]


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

    def verified_receipts(folder, name):
        try:
            data = read(folder, name)
            if not isinstance(data, dict):
                raise ValueError("Invalid receipt")
            return data
        except (KeyError, ValueError, FileNotFoundError) as error:
            problems.append(f"{name}: {type(error).__name__}")
            return {}

    problems = []
    changed = False
    for primary, folder in [(True, "index-candles-1m"), (False, HISTORY + "/index-candles-1m")]:
        receipts = verified_receipts(folder, "verification.json" if primary else "spot-coverage.json")
        for sym in SYMBOLS[:2] if primary else SYMBOLS[2:]:
            try:
                name, source = close_source(sym, receipts.get(sym), children(folder), primary)
                if state["closeSources"].get(sym) == source and state["closes"].get(sym):
                    continue
                path = fetch(folder, name)
                if primary and digest(path, "sha256") != source[0]:
                    raise ValueError("Underlying SHA-256 mismatch")
                closes = json.loads(subprocess.check_output(["node", str(BUILDER), "closes", str(path)]))
                if not isinstance(closes, dict) or not closes:
                    raise ValueError("No verified underlying closes")
                state["closes"][sym] = closes
                state["closeSources"][sym] = source
                changed = True
            except (KeyError, ValueError, FileNotFoundError, subprocess.CalledProcessError) as error:
                problems.append(f"{sym}: {error}")
                for field in ("closes", "closeSources"):
                    if sym in state[field]:
                        del state[field][sym]
                        changed = True

    verified = {}
    for primary, folder in [(True, PRIMARY), (False, HISTORY)]:
        receipts = verified_receipts("", "offline-integrity-summary.json") if primary else verified_receipts(folder, "progress.json")
        if not receipts:
            continue
        try:
            raw_files = children(folder)
        except KeyError:
            problems.append(f"{folder}: missing option folder")
            continue
        for name, raw in raw_files.items():
            receipt = receipts.get(name, {})
            if accepted(name, raw, receipt, primary):
                verified[name] = (folder, raw["md5Checksum"], receipt.get("sha256") if primary else None)
    old = state["windows"]
    for name in list(old):
        if (name not in verified or old[name]["revision"] != verified[name][1]
                or old[name].get("sourceSha") != verified[name][2] or not old[name].get("cycles")
                or any(children(DEST).get(pack["name"], {}).get("md5Checksum") != pack["md5"]
                       for pack in old[name]["cycles"].values())):
            del old[name]
            changed = True
    if changed:
        publish()
    outstanding = [n for n in verified if n not in old]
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
    if problems:
        raise ValueError("Rolling input verification failed: " + "; ".join(problems))


if __name__ == "__main__":
    with TemporaryDirectory() as directory:
        sync(os.environ["DHAN_STAGING_FOLDER_ID"], dhan.drive_credentials(), Path(directory))
