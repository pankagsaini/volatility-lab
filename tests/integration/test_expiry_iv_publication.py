import gzip
import hashlib
import json
from datetime import datetime
from math import log1p
from pathlib import Path

from scripts import publish_expiry_iv as publisher


def test_expiry_minutes_survive_cold_loads_and_source_revisions(tmp_path, monkeypatch):
    day = "2025-12-09"
    sources = {}
    fetched = []
    legs = {"option_greeks": {"iv": 20}, "market_data": {"ltp": 120}}

    def add(hhmmss, spot):
        stamp = day + "T" + ":".join(hhmmss[i:i+2] for i in (0, 2, 4)) + "+05:30"
        rec = {"label": "NIFTY|" + day, "retrieved_at": stamp, "data": [
            {"underlying_key": "NSE_INDEX|Nifty 50", "expiry": day, "strike_price": k,
             "underlying_spot_price": spot, "call_options": dict(legs, instrument_key=f"NSE_FO|{k}CE"),
             "put_options": dict(legs, instrument_key=f"NSE_FO|{k}PE")} for k in (25000, 25050)]}
        report = {"provider": "Upstox", "mode": "snapshot", "status": "complete", "day": day,
                  "catalogue": {"indices": {"NIFTY": {"option_expiries": [day]}}},
                  "retrieved_at": stamp, "records": [rec]}
        name = day + "_snapshot_" + hhmmss + "_complete.json.gz"
        sources[name] = gzip.compress(json.dumps(report).encode())

    class Reader:
        def inventory(self, since, through):
            assert since == through == day
            return {day: [{"name": k, "md5Checksum": hashlib.md5(v, usedforsecurity=False).hexdigest()}
                          for k, v in sorted(sources.items())]}

    def download(reader, day, raw, batch):
        paths = []
        for f in batch:
            name = f["name"]
            path = Path(raw) / name
            path.write_bytes(sources[name])
            fetched.append(name)
            paths.append(path)
        return paths

    monkeypatch.setattr(publisher, "fetch_captures", download)
    add("091502", 25001)
    add("091544", 25047)
    add("091708", 25001)
    cache, output = tmp_path / "cache", tmp_path / "public"

    def read():
        publisher.publish("primary", Reader(), day, cache, output, settlement_reader=lambda *_: {})
        return json.loads((output / f"{day}-primary.json").read_bytes())["series"]["NIFTY"]

    assert [p[1:] for p in read()] == [[25050, 20], [25000, 20]]
    fetched.clear()
    assert len(read()) == 2 and not fetched
    legs["option_greeks"]["iv"] = 0
    add("091544", 25045)
    assert [p[1:] for p in read()] == [[25050, None], [25000, 20]]
    assert len(fetched) == 1


def test_settlement_requires_expiring_options_and_agreement(tmp_path, monkeypatch):
    day = "2025-12-09"
    windows = {"NIFTY": {"end": 0}}
    common = dict(TckrSymb="NIFTY", FininstrmActlXpryDt=day, FinInstrmTp="IDO",
                  SttlmPric="25930.51", UndrlygPric="25935.35", ClsPric="2")
    rows = [dict(common, StrkPric=k, OptnTp=side) for k in ("25900", "26000") for side in ("CE", "PE")]
    rows += [dict(rows[0], FinInstrmTp="IDF", SttlmPric="1"),
             dict(rows[0], FininstrmActlXpryDt="2025-12-16", SttlmPric="5")]
    calls = []

    def exchange_file(exchange, date):
        calls.append((exchange, date.isoformat()))
        return "url", "a"*64, rows

    monkeypatch.setattr(publisher, "exchange_file", exchange_file)
    assert publisher.official_settlements(day, {"NIFTY": {"end": 10**15}}, tmp_path) == {}
    assert not calls
    first = publisher.official_settlements(day, windows, tmp_path)
    assert calls == [("NSE", day)]
    assert first["NIFTY"]["price"] == 25930.51
    assert first["NIFTY"]["field"] == "SttlmPric"
    assert publisher.official_settlements(day, windows, tmp_path) == first

    def outage(*_):
        raise OSError

    monkeypatch.setattr(publisher, "exchange_file", outage)
    assert publisher.official_settlements(day, windows, tmp_path) == first
    monkeypatch.setattr(publisher, "exchange_file", exchange_file)
    rows[0]["SttlmPric"] = "25935.35"
    assert publisher.official_settlements(day, windows, tmp_path) == {}
    rows[0]["SttlmPric"] = "25930.51"
    del rows[0]["StrkPric"]
    assert publisher.official_settlements(day, windows, tmp_path) == {}


def test_weekly_parity_rates_use_only_verified_pre_quote_receipts(tmp_path, monkeypatch):
    day = "2025-12-09"
    at = int(datetime.fromisoformat(day+"T10:00:00+05:30").timestamp()*1000)
    observations = {"NIFTY": [[at, at, 25900, "parity", at, 25900, 2.5]]}
    valid = dict(checked_at=day+"T09:59:59+05:30", sha256="a"*64, yield_percent=6,
                 source="https://www.rbi.org.in/", model_rate=log1p(.06*91/365)*365/91)
    late = dict(valid, checked_at=day+"T10:00:01+05:30")
    stale = dict(valid, checked_at="2025-12-02T09:59:59+05:30")

    def fetch(name, size):
        if name == "pricing-inputs.json":
            return {"schema": 1, "rate": late}
        return {"schema": 1, "rate_observations": [valid, stale, dict(valid, model_rate=.07)]}

    monkeypatch.setattr(publisher, "fetch_json", fetch)
    assert publisher.parity_rates(day, observations, tmp_path) == [valid]

    def outage(*_):
        raise OSError

    monkeypatch.setattr(publisher, "fetch_json", outage)
    assert publisher.parity_rates(day, observations, tmp_path) == [valid]
    assert publisher.parity_rates(day, {}, tmp_path) == []
