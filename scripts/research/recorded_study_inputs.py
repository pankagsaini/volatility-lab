"""Materialize only checksum-matched Upstox recordings from the published replay manifest."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import gzip
from hashlib import sha256
import json
from pathlib import Path
import re

import requests


def materialize(manifest, folder, baseline):
    folder.mkdir(exist_ok=True, parents=True)
    def copy(item):
        name, digest = item["file"], item["sha256"]
        if not re.fullmatch(r"(?:NIFTY|BANKNIFTY|FINNIFTY|MIDCPNIFTY|SENSEX)-\d{4}-\d\d-\d\d\.json", name):
            raise ValueError("Invalid replay name")
        for candidate in (folder/name, baseline/name):
            if candidate.exists():
                data = candidate.read_bytes()
                if sha256(data).hexdigest() == digest:
                    if candidate != folder/name:
                        (folder/name).write_bytes(data)
                    return
        if item.get("storage") == "archive":
            url = f"https://raw.githubusercontent.com/pankagsaini/volatility-lab/{manifest['archiveRevision']}/replay/{name}"
        elif item.get("storage") == "release":
            url = f"https://github.com/pankagsaini/volatility-lab/releases/download/replay-{item['date'][:7]}/{name[:-5]}-{digest}.json.gz"
        else:
            url = "https://volatilitylab.in/backtest-data/replay/"+name
            if item.get("storage") == "gzip":
                url += ".gz"
        response = requests.get(url, timeout=90)
        response.raise_for_status()
        data = response.content
        if item.get("storage") in ("release", "gzip") and data.startswith(b"\x1f\x8b"):
            data = gzip.decompress(data)
        if sha256(data).hexdigest() != digest:
            raise ValueError("Replay digest mismatch: "+name)
        (folder/name).write_bytes(data)
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(copy, [r for r in manifest["sessions"] if not r.get("source","").startswith("Dhan")]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("manifest", "folder", "baseline"):
        parser.add_argument(key, type=Path)
    args = parser.parse_args()
    materialize(json.loads(args.manifest.read_bytes()), args.folder, args.baseline)
