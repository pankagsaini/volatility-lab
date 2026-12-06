"""Archive one NIFTY front-weekly put for the November 30, 2026 replay."""

from datetime import date, datetime
from hashlib import sha256
import json
from math import isfinite
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic

import dhan_options_downloader as dhan


DAY = date(2026, 11, 30)
END = date(2026, 12, 1)
STRIKE = 25800
DIRECTORY = "backtest-minute-recovery"
GAPS = frozenset("09:57 09:58 09:59 10:00 10:01 10:02 10:03 10:18 10:23 10:57 11:09 12:37 14:20 14:21 14:44 14:54".split())


def extract(request, response):
    data, _ = dhan.normalize_candles(response, "charts/rollingoption", request)
    prices = {}
    for epoch, strike, volume, low, high, close in zip(
        *(data[k] for k in ("timestamp", "strike", "volume", "low", "high", "close")), strict=True
    ):
        start = datetime.fromtimestamp(epoch, dhan.IST)
        if start.date() != DAY or strike != STRIKE:
            continue
        end = datetime.fromtimestamp(epoch + 60, dhan.IST).strftime("%H:%M")
        if end in GAPS and all(isinstance(x, (float, int)) and isfinite(x) for x in (volume, low, high, close)):
            if volume > 0 and 0 < low <= close <= high:
                prices[end] = close
    return prices


def recover(root, staging, credentials):
    mirror = dhan.DriveMirror(staging, root, credentials, history_name=DIRECTORY)
    dhan.DRIVE_MIRROR = mirror
    mirror.pull_startup_state()
    if dhan.legacy_busy(root):
        raise RuntimeError("The legacy Drive writer is still active.")
    folder = root / DIRECTORY
    files = mirror._list_children(mirror.history_id)
    selectors = [
        item for item in dhan.series("NIFTY", DAY, END, False)
        if item[0].startswith("WEEK_1_") and item[0].endswith("_PUT")
    ]
    prices = {clock: set() for clock in GAPS}
    hashes = {}
    dhan.RUN_DEADLINE = monotonic() + 320 * 60
    dhan.request_pacer = dhan.DownloadPacer(root / "options-request-budget.json")
    with dhan.open_dhan_session_from_env() as session:
        if any(f"NIFTY_{DAY}_{key}.json" not in files for key, _, _ in selectors):
            profile = dhan.call_api_with_retries(session, "profile")
            if str(profile.get("dataPlan", "")).lower() != "active":
                raise RuntimeError("Dhan did not confirm an active historical data subscription.")
            session.headers["client-id"] = str(profile.get("dhanClientId") or profile["clientId"])
        for key, endpoint, request in selectors:
            path = folder / f"NIFTY_{DAY}_{key}.json"
            if path.name in files:
                mirror._download_file(files[path.name]["id"], path)
                packet = json.loads(path.read_bytes())
                if packet["provider"] != "Dhan" or packet["endpoint"] != endpoint or packet["request"] != request:
                    raise ValueError("Private receipt does not match the requested contract.")
                marks = extract(request, packet["response"])
            else:
                response = dhan.call_api_with_retries(session, endpoint, request)
                marks = extract(request, response)
                packet = dict(provider="Dhan", endpoint=endpoint, request=request, response=response)
                path.write_bytes(json.dumps(packet, separators=(",", ":"), allow_nan=False).encode())
                mirror._upload_file(mirror.history_id, path, "application/json", children=files)
            hashes[path.name] = sha256(path.read_bytes()).hexdigest()
            for clock, price in marks.items():
                prices[clock].add(price)
    receipt = folder / f"NIFTY_{DAY}_{STRIKE}_PE.json"
    verified = {clock: next(iter(values)) for clock, values in sorted(prices.items()) if len(values) == 1}
    missing = sorted(GAPS - verified.keys())
    receipt.write_text(json.dumps({
        "day": str(DAY), "symbol": "NIFTY", "cycle": "WEEK", "rank": 1,
        "strike": STRIKE, "side": "PE", "minute_basis": "bar end IST",
        "closes": verified, "unresolved": missing, "sources": hashes,
    }, indent=2), encoding="utf8")
    mirror._upload_file(mirror.history_id, receipt, "application/json")
    print(f"Verified {len(verified)} of {len(GAPS)} requested minutes in private Drive.")
    if missing:
        raise RuntimeError("Some requested minutes had missing or conflicting traded closes.")


if __name__ == "__main__":
    staging = os.environ["DHAN_STAGING_FOLDER_ID"]
    credentials = dhan.drive_credentials()
    docs, doc_id = dhan.lock_document(credentials, staging)
    owner = f"github-{os.environ['GITHUB_RUN_ID']}-attempt-{os.environ['GITHUB_RUN_ATTEMPT']}"
    with dhan.exclusive_writer(docs, doc_id, owner) as acquired:
        if not acquired:
            raise RuntimeError("Another archive job owns the shared writer lock. Retry after it finishes.")
        with TemporaryDirectory() as tmp:
            recover(Path(tmp), staging, credentials)
