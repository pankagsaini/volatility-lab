"""Recover dated Dhan observations into the private archive."""

from datetime import date, datetime, timedelta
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


def archive_receipts(mirror, root, day, selectors):
    folder = root / mirror.history_name
    files = mirror._list_children(mirror.history_id)
    dhan.RUN_DEADLINE = monotonic() + 320 * 60
    dhan.request_pacer = dhan.DownloadPacer(root / "options-request-budget.json")
    with dhan.open_dhan_session_from_env() as session:
        if any(f"{symbol}_{day}_{key}.json" not in files for symbol, key, _, _ in selectors):
            profile = dhan.call_api_with_retries(session, "profile")
            if str(profile.get("dataPlan", "")).lower() != "active":
                raise RuntimeError("Dhan did not confirm an active historical data subscription.")
            session.headers["client-id"] = str(profile.get("dhanClientId") or profile["clientId"])
        for symbol, key, endpoint, request in selectors:
            path = folder / f"{symbol}_{day}_{key}.json"
            if path.name in files:
                mirror._download_file(files[path.name]["id"], path)
                packet = json.loads(path.read_bytes())
                if (packet["provider"], packet["endpoint"], packet["request"]) != ("Dhan", endpoint, request):
                    raise ValueError("Private receipt does not match the requested contract.")
            else:
                response = dhan.call_api_with_retries(session, endpoint, request)
                dhan.normalize_candles(response, endpoint, request)
                packet = dict(provider="Dhan", endpoint=endpoint, request=request, response=response)
                path.write_bytes(json.dumps(packet, separators=(",", ":"), allow_nan=False).encode())
                mirror._upload_file(mirror.history_id, path, "application/json", children=files)
            yield symbol, key, path, request, packet["response"]


def recover(root, mirror):
    selectors = [
        ("NIFTY", key, endpoint, request) for key, endpoint, request in dhan.series("NIFTY", DAY, END, False)
        if key.startswith("WEEK_1_") and key.endswith("_PUT")
    ]
    prices = {clock: set() for clock in GAPS}
    hashes = {}
    for _, _, path, request, response in archive_receipts(mirror, root, DAY, selectors):
        hashes[path.name] = sha256(path.read_bytes()).hexdigest()
        for clock, price in extract(request, response).items():
            prices[clock].add(price)
    receipt = root / mirror.history_name / f"NIFTY_{DAY}_{STRIKE}_PE.json"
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


def recover_chart_close(root, mirror):
    from dhan_chart_history import SYMBOL_SPEC, paired_iv
    from volatility_lab.core.market_calendar import session_window

    day = date(2026, 11, 27)
    bar = int((session_window(day)[1] - timedelta(minutes=1)).timestamp())
    selectors = []
    # Neither index expires on this session. Use front weekly NIFTY and front monthly BANKNIFTY.
    for symbol, (cycle, _, _) in SYMBOL_SPEC.items():
        for key, endpoint, request in dhan.series(symbol, day, day + timedelta(days=1), False):
            if key in (f"{cycle}_1_ATM_CALL", f"{cycle}_1_ATM_PUT"):
                selectors.append((symbol, key, endpoint, request))
    legs = {symbol: {} for symbol in SYMBOL_SPEC}
    for symbol, key, _, request, response in archive_receipts(mirror, root, day, selectors):
        data, _ = dhan.normalize_candles(response, "charts/rollingoption", request)
        if bar in data["timestamp"]:
            i = data["timestamp"].index(bar)
            if data["volume"][i] > 0 and 0 < data["low"][i] <= data["close"][i] <= data["high"][i]:
                legs[symbol][key.rsplit("_", 1)[1]] = tuple(data[k][i] for k in ("strike", "spot", "iv"))
    for symbol, (_, step, _) in SYMBOL_SPEC.items():
        value = paired_iv(legs[symbol].get("CALL"), legs[symbol].get("PUT"), step)
        print(f"{symbol} {day} closing ATM IV (%):", round(value, 6) if value is not None else "unavailable")


if __name__ == "__main__":
    staging = os.environ["DHAN_STAGING_FOLDER_ID"]
    credentials = dhan.drive_credentials()
    docs, doc_id = dhan.lock_document(credentials, staging)
    owner = f"github-{os.environ['GITHUB_RUN_ID']}-attempt-{os.environ['GITHUB_RUN_ATTEMPT']}"
    with dhan.exclusive_writer(docs, doc_id, owner) as acquired:
        if not acquired:
            raise RuntimeError("Another archive job owns the shared writer lock. Retry after it finishes.")
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            chart = os.environ.get("RECOVERY_TARGET") == "nov27-chart"
            mirror = dhan.DriveMirror(staging, root, credentials, history_name="chart-close-recovery" if chart else DIRECTORY)
            dhan.DRIVE_MIRROR = mirror
            mirror.pull_startup_state()
            if dhan.legacy_busy(root):
                raise RuntimeError("The legacy Drive writer is still active.")
            if chart:
                recover_chart_close(root, mirror)
            else:
                recover(root, mirror)
