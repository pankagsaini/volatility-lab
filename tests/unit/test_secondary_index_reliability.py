from datetime import datetime, timedelta
import json

import pytest

from scripts import publish_index_research as research
from scripts.close_surface_history import close_observation
from volatility_lab.core.market_calendar import IST
from volatility_lab.storage.unified_history import capture_surface


@pytest.mark.parametrize("symbol,step", [("SENSEX",100),("FINNIFTY",50),("MIDCPNIFTY",25)])
def test_native_marks_require_the_correct_exchange_and_independent_receipts(symbol, step):
    day = "2026-12-10"
    expiry = "2026-12-31" if symbol == "SENSEX" else "2026-12-29"
    key = research.KEYS[symbol]
    exchange = key[:3]
    origin = datetime.fromisoformat(day+"T15:45:00+05:30")
    chain_at = origin + timedelta(seconds=5)
    spot_at = origin + timedelta(seconds=7)
    received = origin + timedelta(seconds=9)
    rows = []
    for i in range(-5,6):
        k = 25000+step*i
        row = {"strike_price":k,"underlying_key":key,"underlying_spot_price":25001,"expiry":expiry}
        for side, iv in (("call_options",12),("put_options",16)):
            row[side] = {"instrument_key":f"{exchange}_FO|{k}{side}","option_greeks":{"iv":iv}}
        rows.append(row)
    chain = {"label":symbol+"|"+expiry,"chain_retrieved_at":chain_at.isoformat(),"retrieved_at":received.isoformat(),"data":rows}
    quote = {"instrument_token":key,"timestamp":spot_at.isoformat()}
    quotes = {"label":"quotes","retrieved_at":received.isoformat(),"data":{"index":quote}}
    listing = {"option_expiries":[expiry],"contracts":{expiry:{"weekly":False,"lot_size":25}}}
    report = {"day":day,"feed":"index-pilot","status":"partial","provider":"Upstox","mode":"snapshot",
              "catalogue":{"day":day,"indices":{symbol:listing}},"records":[chain,quotes],"retrieved_at":received.isoformat()}
    assert close_observation(report,symbol,origin)["IV"] == 14
    quote["timestamp"] = (received+timedelta(seconds=1)).isoformat()
    assert close_observation(report,symbol,origin) is None
    chain["retrieved_at"] = chain["chain_retrieved_at"] = report["retrieved_at"] = day+"T15:15:05+05:30"
    surface = capture_surface(report,symbol)
    assert surface["atm_iv_pct"] == 14 and surface["skew_2_pp"] == 4
    rows[5]["put_options"]["instrument_key"] = "WRONG_FO|12"
    assert capture_surface(report,symbol) is None


def test_one_bad_mark_is_retried_without_blocking_a_later_session(monkeypatch):
    failed, good = "2026-12-02_1515", "2026-12-03_close_BFO"
    monkeypatch.setattr(research,"relay",lambda action:{"feed":"index-pilot","marks":{failed:"a",good:"b"}})
    def read(key, stamp):
        if key == failed:
            raise ValueError("Bad response")
        return {"stamp":stamp,"rows":{}}
    monkeypatch.setattr(research,"read_mark",read)
    bundle = {"marks":{}}
    research.refresh_marks(bundle,datetime(2026,12,3,tzinfo=IST).date())
    assert list(bundle["marks"]) == [good]


def test_pages_retains_dhan_backfill_when_newer_checkpoint_lacks_it(tmp_path, monkeypatch):
    day = "2026-12-03"
    output = tmp_path / "index-research.json"
    cache = tmp_path / "checkpoint.json"
    indices = {symbol: {"series": [["2026-12-02"]], "atm_iv_history": [
        ["2026-12-02", 16, "dhan_historical"], [day, 18, "dhan_historical"]]} for symbol in research.KEYS}
    base = {"schema": 1, "published_at": "a", "indices": indices, "marks": {}}
    output.write_text(json.dumps(base))
    row = {"date": day, "expiry": day, "source": "upstox_live", "atm_iv_pct": 52, "next_iv_pct": 21}
    for entry in indices.values():
        entry["atm_iv_history"] = []
    cache.write_text(json.dumps(dict(base, published_at="b", marks={day + "_1515": {"rows": {"SENSEX": row}}})))

    def offline(*args, **kwargs):
        raise OSError("offline")

    for name in ("daily_frame", "fetch_json", "relay", "dividend", "exchange_listings"):
        monkeypatch.setattr(research, name, offline)
    research.build(output, checkpoint=cache)
    published = json.loads(output.read_bytes())["indices"]
    assert published["SENSEX"]["atm_iv_history"] == [
        ["2026-12-02", 16, "dhan_historical"], [day, 21, "upstox_live"]]
    for symbol in ("FINNIFTY", "MIDCPNIFTY"):
        assert published[symbol]["atm_iv_history"][-1] == [day, 18, "dhan_historical"]


def test_pages_retains_dated_secondary_forecasts_after_calendar_horizon(tmp_path, monkeypatch):
    class UnknownYear(datetime):
        @classmethod
        def now(cls, tz):
            return datetime(2027, 1, 4, 18, tzinfo=tz)

    day = "2026-12-31"
    stamp = day + "T17:00:00+05:30"
    release = {"schema": 1, "marks": {}, "published_at": stamp, "indices": {
        symbol: {"series": [[day, 100]], "forecast": {"training_through": day, "generated_at": stamp,
                 "expiries": [{"expiry": "2027-01-19", "egarch": 10, "sessions": 10}]}} for symbol in research.KEYS}}
    output = tmp_path / "index-research.json"
    output.write_text(json.dumps(release))
    monkeypatch.setattr(research, "datetime", UnknownYear)
    monkeypatch.setattr(research, "fetch_json", lambda *_: release)
    monkeypatch.setattr(research, "refresh_marks", lambda *_: pytest.fail("Calendar is unverified"))
    research.build(output)
    result = json.loads(output.read_bytes())
    assert result["published_at"] == stamp and result["calendar_status"] == "Awaiting sourced 2027 calendar"
    for entry in result["indices"].values():
        assert entry["forecast"]["generated_at"] == stamp
        assert entry["forecast"]["training_through"] == day
        assert "egarch" not in entry["forecast"]["expiries"][0]
