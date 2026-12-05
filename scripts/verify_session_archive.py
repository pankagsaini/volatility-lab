"""Check that the live Backtest manifest and replay bytes match the imported sessions."""
import argparse
import hashlib
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

ROOT = "https://volatilitylab.in/backtest-data/replay/"
RAW = "https://raw.githubusercontent.com/pankagsaini/volatility-lab/"
NAME = re.compile(r"(NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)-\d{4}-\d{2}-\d{2}\.json")


def verify(proof, revision=None):
    manifest = requests.get(ROOT + "manifest.json", params={"verify": int(time.time())},
                            timeout=(6, 30))
    manifest.raise_for_status()
    catalog = manifest.json()
    if revision and catalog.get("archiveRevision") != revision:
        raise ValueError("Waiting for publication of the saved archive revision")
    rows = {r["file"]: r for r in catalog["sessions"]}
    def check(row):
        name = row["file"]
        if not NAME.fullmatch(name) or name != f"{row['symbol']}-{row['date']}.json":
            raise ValueError("Invalid replay filename")
        published = rows[name]
        if any(row.get(k) != published.get(k) for k in ("sha256", "first", "last", "points", "coverage", "coverageByExpiry")):
            raise ValueError(f"Waiting for {name} to match the import")
        url = ROOT + name
        if published.get("storage") == "archive":
            sha = catalog["archiveRevision"]
            if not re.fullmatch("[a-f0-9]{40}", sha):
                raise ValueError("Invalid archive revision")
            url = RAW + sha + "/replay/" + name
        with requests.get(url, stream=True, timeout=(8, 90)) as response:
            response.raise_for_status()
            digest = hashlib.sha256()
            for block in response.iter_content(262144):
                digest.update(block)
        if digest.hexdigest() != row["sha256"]:
            raise ValueError(f"Checksum mismatch for {name}")
        return f"{row['symbol']}  {row['date']}  {row['points']} timestamps  SHA-256 verified"
    with ThreadPoolExecutor(max_workers=4) as workers:
        for line in workers.map(check, proof):
            print(line, flush=True)


if __name__ == "__main__":
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("proof", type=Path)
    args.add_argument("--revision")
    args.add_argument("--wait", type=int, default=0, help="Maximum time to allow for publication in seconds")
    opts = args.parse_args()
    expected = json.loads(opts.proof.read_bytes())
    until = time.monotonic() + opts.wait
    while True:
        try:
            verify(expected, opts.revision)
            break
        except (requests.RequestException, KeyError, ValueError) as exc:
            if time.monotonic() >= until:
                raise
            print(str(exc)[:180], flush=True)
            time.sleep(30)
