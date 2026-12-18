"""Rotate verified private publication checkpoints. No arbitrary file names or extraction."""
import base64
from datetime import datetime, timezone
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

FILES = ("exchange-calendar/verified.json", "surface-checkpoint/history.json",
         "surface-checkpoint/history.sha256", "index-checkpoint/index-research.json",
         "index-checkpoint/secondary-latest-snapshot.json", "eod-checkpoint/eod-chains.json",
         "eod-checkpoint/replay-pricing.json")
LIMIT = 48 * 1024 * 1024


def validate(files):
    if set(files) != set(FILES):
        raise ValueError("Checkpoint group incomplete")
    for name, data in files.items():
        if name.endswith(".json") and not isinstance(json.loads(data), (dict, list)):
            raise ValueError("Invalid checkpoint")
    if hashlib.sha256(files[FILES[1]]).hexdigest() != files[FILES[2]].decode("ascii").strip():
        raise ValueError("Invalid history checksum")


def pack(root):
    files = {name: (root / name).read_bytes() for name in FILES}
    validate(files)
    body = json.dumps({name: [hashlib.sha256(data).hexdigest(), base64.b64encode(data).decode()]
                       for name, data in files.items()}, separators=(",", ":")).encode()
    if len(body) > LIMIT:
        raise ValueError("Checkpoint too large")
    return gzip.compress(body, compresslevel=5, mtime=0)


def unpack(blob):
    with gzip.GzipFile(fileobj=io.BytesIO(blob)) as source:
        raw = source.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError("Checkpoint too large")
    files = {}
    for name, (digest, encoded) in json.loads(raw).items():
        data = base64.b64decode(encoded, validate=True)
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("Checkpoint checksum did not match")
        files[name] = data
    validate(files)
    return files


def restore(root, files):
    validate(files)
    for name in FILES:
        path = root / name
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(files[name])


def verify_download(mirror, item, dest):
    if not 0 < int(item["size"]) <= LIMIT:
        raise ValueError("Invalid remote size")
    mirror._download_file(item["id"], dest)
    raw = dest.read_bytes()
    if hashlib.md5(raw, usedforsecurity=False).hexdigest() != item["md5Checksum"]:
        raise ValueError("Remote checksum mismatch")
    return unpack(raw)


def sync(mode, root, mirror, scratch, now):
    slots = [f"publication-{n}.json.gz" for n in range(7)]
    folder = mirror.history_id
    items = mirror._list_children(folder)
    if mode == "restore":
        ordered = sorted((items[n] for n in slots if n in items), key=lambda x: x["modifiedTime"], reverse=True)
        for item in ordered:
            try:
                files = verify_download(mirror, item, scratch / "candidate.gz")
            except Exception:
                print("::warning::A backup copy failed verification. Checking the previous generation.")
                continue
            restore(root, files)
            print("Verified private backup available for cache misses.")
            return
        if ordered:
            raise ValueError("No valid backup")
        print("Initial run. Existing caches and published sources will seed the first backup.")
        return
    if mode != "save":
        raise ValueError("Unexpected operation")
    path = scratch / slots[now.weekday()]
    data = pack(root)
    path.write_bytes(data)
    item = mirror._upload_file(folder, path, "application/gzip", children=items)
    files = verify_download(mirror, item, scratch / "read-back.gz")
    if any(files[k] != (root / k).read_bytes() for k in FILES):
        raise ValueError("Read-back differs from validated publication")
    print("Seven publication checkpoints verified by Drive read-back.")


def main(mode):
    from scripts.dhan_options_downloader import DriveMirror
    from scripts.archive_access import backup_credentials
    now = datetime.now(timezone.utc)
    root = Path(os.environ["RUNNER_TEMP"])
    with TemporaryDirectory() as scratch:
        mirror = DriveMirror(os.environ["DHAN_STAGING_FOLDER_ID"], Path(scratch), backup_credentials(),
                             history_name="publication-checkpoints-v1")
        sync(mode, root, mirror, Path(scratch), now)
    if mode == "save":
        (root / "publication-verified.txt").write_text(now.isoformat() + "\n")


if __name__ == "__main__":
    try:
        main(sys.argv[1])
    except Exception as exc:
        print(f"::warning::Private publication backup {sys.argv[1]} unavailable ({type(exc).__name__}).")
        sys.exit(1)
