import gzip
import hashlib
import json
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
             "underlying_spot_price": spot, "call_options": legs, "put_options": legs} for k in (25000, 25050)]}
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
        publisher.publish("primary", Reader(), day, cache, output)
        return json.loads((output / f"{day}-primary.json").read_bytes())["series"]["NIFTY"]

    assert [p[1:] for p in read()] == [[25050, 20], [25000, 20]]
    fetched.clear()
    assert len(read()) == 2 and not fetched
    legs["option_greeks"]["iv"] = 0
    add("091544", 25045)
    assert [p[1:] for p in read()] == [[25050, None], [25000, 20]]
    assert len(fetched) == 1
