"""Official closing-chain rates must be observable before the session cutoff."""
from datetime import date, datetime, timedelta
import json
import math

import pytest

from scripts import publish_eod_chains as eod

SYMBOLS = set.union(*eod.SYMBOLS.values())
DAY = date(2026, 12, 8)
CLOSE = eod.session_window(DAY)[1]
BEFORE = CLOSE - timedelta(hours=2)
NEXT = CLOSE + timedelta(hours=18)


def receipt(when, percent):
    return {"source": "https://www.rbi.org.in/", "sha256": "a" * 64,
            "checked_at": when.isoformat(), "yield_percent": percent,
            "model_rate": math.log1p(percent / 100 * 91 / 365) * 365 / 91}


def inputs(rate):
    data = json.loads((eod.ROOT / "docs/pricing-inputs.json").read_bytes())
    data.update(rate=rate, checked_at=rate["checked_at"])
    for div in data["dividends"].values():
        div["checked_at"] = rate["checked_at"]
    return data


def test_preclose_rate_survives_overnight_refresh_and_fresh_checkout(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return (NEXT + timedelta(minutes=1)).astimezone(tz)

    monkeypatch.setattr(eod, "datetime", Clock)

    def unavailable(*args):
        raise OSError("offline")

    monkeypatch.setattr(eod, "fetch_json", unavailable)
    research = {"indices": {sym: {} for sym in SYMBOLS}}
    output = tmp_path / "eod-chains.json"
    checkpoint = tmp_path / "checkpoint.json"
    prior_day = DAY - timedelta(days=1)
    verified = receipt(BEFORE, 6.1081)
    following = receipt(NEXT, 6.5)
    initial = {"schema": 1, "indices": {
        sym: {"day": str(prior_day), "contracts": {}} for sym in SYMBOLS}}
    output.write_text(json.dumps(initial))
    monkeypatch.setattr(eod, "exchange_file", unavailable)
    eod.build(output, inputs(verified), research, prior_day, checkpoint)
    saved = json.loads(checkpoint.read_bytes())
    assert all(entry["rate"] is None for entry in saved["indices"].values())
    assert saved["rate_observations"] == [verified]

    # Pages starts with the checked-in file. Only its restored checkpoint has yesterday's rate.
    output.write_text(json.dumps(initial))

    def exchange_file(exchange, day):
        rows = [dict(TckrSymb=s, FininstrmActlXpryDt="2026-12-29", FinInstrmTp="IDO",
                     UndrlygPric="100", TtlTradgVol="2", ClsPric="4", StrkPric="100",
                     OptnTp=side, OpnIntrst="10") for s in eod.SYMBOLS[exchange] for side in ("CE", "PE")]
        rows.extend(dict(row, FinInstrmTp="IDF", ClsPric="101") for row in rows.copy() if row["OptnTp"] == "CE")
        return "exchange-report", "b" * 64, rows

    monkeypatch.setattr(eod, "exchange_file", exchange_file)
    eod.build(output, inputs(following), research, DAY, checkpoint)
    restored = json.loads(output.read_bytes())
    assert restored["rate_observations"] == [verified, following]
    for symbol, entry in restored["indices"].items():
        close, = restored["historical_atm_closes"][symbol]
        assert close["rate"] == verified["model_rate"] and close["contracts"]["2026-12-29"]["future"] == 101
        assert entry["day"] == str(DAY)
        assert entry["rate"] == verified["model_rate"]
        assert entry["rate_checked_at"] == verified["checked_at"]
        assert entry["rate_sha256"] == verified["sha256"]

    # A previously published price-only close is also repairable during an exchange outage.
    for entry in restored["indices"].values():
        entry["rate"] = None
    checkpoint.write_text(json.dumps(restored))
    output.write_text(json.dumps(initial))
    monkeypatch.setattr(eod, "exchange_file", unavailable)
    eod.build(output, inputs(following), research, DAY, checkpoint)
    assert all(row["rate"] == verified["model_rate"] for row in json.loads(output.read_bytes())["indices"].values())


def test_close_boundary_and_receipt_order():
    earlier, exact, later = (receipt(t, i) for t, i in
                             [(BEFORE, 6), (CLOSE, 6.1), (CLOSE + timedelta(seconds=1), 6.2)])
    kept, selected = eod.closing_rate([{"rate_observations": [later, exact, earlier, exact]}], later, CLOSE, NEXT)
    assert kept == [earlier, exact, later] and selected == exact


@pytest.mark.parametrize("invalid", [
    {"checked_at": (CLOSE - timedelta(days=7, seconds=1)).isoformat()},
    {"checked_at": (CLOSE + timedelta(seconds=1)).isoformat()},
    {"checked_at": CLOSE.replace(tzinfo=None).isoformat()},
    {"source": "https://example.org"}, {"sha256": "invalid"}, {"model_rate": .2},
])
def test_unverified_or_out_of_window_rates_leave_price_only(invalid):
    rate = {**receipt(BEFORE, 6.1), **invalid}
    _, selected = eod.closing_rate([{"rate_observations": [rate]}], receipt(NEXT, 6.2), CLOSE, NEXT)
    assert not selected
