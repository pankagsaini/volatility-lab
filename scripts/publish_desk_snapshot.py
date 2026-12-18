"""Prefer a complete Cloudflare group. Keep the validated Google fallback intact on failure."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
import re
import subprocess

import requests

from scripts import reconcile_snapshots as a
from scripts.publish_secondary_snapshot import validated
from scripts.refresh_forecasts import write_public_snapshot

DOCS = a.ROOT/"docs"


def fetch(s):
    a.check(s in a.KEYS)
    origin = re.search(r"const origin = '(https://vl-desk-static\.[a-z0-9-]+\.workers\.dev)'",
                       (DOCS/"scripts/d1-feed.js").read_text(encoding="utf-8"))[1]
    r = requests.get(origin+"/v1/"+s, timeout=(6, 18), allow_redirects=False)
    a.check(r.status_code == 200 and len(r.content) <= 8_000_000)
    return r.json()


def publish(group, folder=DOCS):
    dest = folder/("latest-snapshot.json" if group == "primary" else "secondary-latest-snapshot.json")
    prior = json.loads(dest.read_bytes()) if dest.exists() else {}
    history = json.loads((folder/"index-research.json").read_bytes()) if group == "secondary" else {}
    with ThreadPoolExecutor(3) as pool:
        rows = list(pool.map(fetch, a.GROUPS[group]))
    now = datetime.now(a.IST)
    source = dict(group=group, rows=rows, prior=prior, research=history)
    result = subprocess.run(["node", str(a.ROOT/"scripts/desk_snapshot.cjs")], input=a.encode(source),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, check=True, timeout=25)
    doc = json.loads(result.stdout)
    if prior.get("retrieved_at"):
        previous = datetime.fromisoformat(prior["retrieved_at"])
        if a.minute(previous) > a.minute(datetime.fromisoformat(doc["retrieved_at"])):
            raise ValueError("Newer Google session available")
    temp = dest.with_suffix(".tmp")
    if group == "primary":
        write_public_snapshot(doc, temp, now)
    else:
        temp.write_bytes(a.encode(validated(doc, now)))
    public = json.loads(temp.read_bytes())
    # The independent monitor streams only the first 8 KiB. Keep the
    # capture header before the option chain, even for the secondary feed.
    head = {k: public.pop(k) for k in ("schema", "provider", "mode", "status", "day", "retrieved_at")}
    temp.write_text(json.dumps(dict(head, capture_source="Cloudflare", **public),
                               separators=(",", ":"), allow_nan=False), encoding="utf-8")
    temp.replace(dest)
    print(group, "validated Cloudflare", doc["retrieved_at"], len(doc["records"])-1, "chains")


if __name__ == "__main__":
    for group in a.GROUPS:
        try:
            publish(group)
        except Exception as err:
            print(f"::warning::{group} primary unavailable ({type(err).__name__}). Retaining dated fallback.")
