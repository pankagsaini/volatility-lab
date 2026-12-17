"""Verify a downloaded daily manifest and its VL1 files offline, without data repair."""
import argparse
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re


def require(ok):
    if not ok:
        raise ValueError("Inconsistent archive")


def checked(root, name, digest):
    require(re.fullmatch(r"[A-Za-z0-9_.-]{1,160}", name) and re.fullmatch(r"[a-f0-9]{64}", digest) and digest in name)
    path = root / name
    require(not path.is_symlink() and path.stat().st_size <= 5_000_000)
    raw = path.read_bytes()
    require(sha256(raw).hexdigest() == digest)
    return raw


def verify(path):
    root = path.parent
    manifest = json.loads(checked(root, path.name, path.stem.split("-")[-1]))
    require(manifest["source"] == "Upstox via Cloudflare")
    prefix = f"{manifest['day']}-{manifest['symbol']}-"
    require(path.name.startswith(prefix + "manifest-"))
    times = []
    count = 0
    for receipt in manifest["files"]:
        data = checked(root, receipt["name"], receipt["hash"])
        require(len(data) == receipt["size"])
        header, payload = data.split(b"\n", 1)
        chunk = json.loads(header)
        require(chunk["schema"] == 1 and chunk["symbol"] == manifest["symbol"] and
                chunk["day"] == manifest["day"] and chunk["stats"] == receipt["stats"] and
                chunk["broker"] == "Upstox" and chunk["via"] == "Cloudflare")
        require(receipt["name"].startswith(prefix) and receipt["name"].endswith(".vl1"))
        require(0 < len(chunk["times"]) == chunk["stats"]["expected"])
        require(all(r["symbol"] == chunk["symbol"] and r["minute"] in chunk["times"] and
                    r["minute"] <= r["requested_ms"] <= r["received_ms"] < r["minute"] + 60000
                    and r["expiry"] in chunk["dates"] for r in chunk["iv"]))
        times.extend(chunk["times"])
        offset = 0
        for e in chunk["entries"]:
            require(e["symbol"] == chunk["symbol"] and e["minute"] in chunk["times"] and
                    e["minute"] <= e["requested_ms"] <= e["received_ms"] < e["minute"] + 60000)
            require(e["offset"] == offset and e["size"] > 0)
            end = offset + e["size"]
            record = json.loads(gzip.decompress(payload[offset:end]))
            if e["kind"] == "chain":
                require(record and all(r["expiry"] == e["expiry"] for r in record))
            else:
                require(e["kind"] == "book" and {"quotes", "batches", "contracts"} <= record.keys())
            offset = end
            count += 1
        require(offset == len(payload))
    require(times and times == manifest["slots"] == sorted(set(times)))
    require(all(isinstance(t, int) and t % 60000 == 0 for t in times))
    return dict(symbol=manifest["symbol"], day=manifest["day"], slots=len(times), members=count,
                paired=sum(r["stats"]["front"] for r in manifest["files"]),
                full=sum(r["stats"]["full"] for r in manifest["files"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("manifest", type=Path)
    print(json.dumps(verify(parser.parse_args().manifest)))
