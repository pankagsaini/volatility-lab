"""Source and publication boundaries for the historical Dhan chart."""
from datetime import date, datetime
from hashlib import sha256
import json
import zipfile

import pytest

from scripts import dhan_chart_history as chart
from scripts import dhan_options_downloader as dhan
from scripts.publish_chart_history import daily_chart_history, read_chart_history


def test_rolling_atm_requires_two_positive_legs_in_the_same_center():
    assert chart.paired_iv((25000, 25001, 12), (25000, 24999, 14), 50) == 13
    for put in [None, (25000, 25001, 0), (25000, 25001, None), (25050, 25001, 14),
                (25000, 25025, 14), (25000, 25051, 14)]:
        assert chart.paired_iv((25000, 25001, 12), put, 50) is None


def test_extracts_only_matching_archive_minutes_and_verifies_digests(tmp_path, monkeypatch):
    start, end = date(2026, 11, 9), date(2026, 11, 14)
    monkeypatch.setattr(dhan, "windows", lambda *_: [(start, end)])
    inventory = {"files": []}
    # Holiday, wrong minute, absent spot, zero put and an eligible observation.
    times = [int(datetime.fromisoformat("2026-11-" + stamp + "+05:30").timestamp())
             for stamp in ("10T15:15", "09T15:14", "11T15:15", "12T15:15", "13T15:15", "09T15:15")]
    for symbol, (cycle, _, _) in chart.SYMBOL_SPEC.items():
        path = tmp_path / f"{symbol}_{start}_{end}.zip"
        checks = {}
        with zipfile.ZipFile(path, "w") as archive:
            for key, endpoint, req in dhan.series(symbol, start, end, False):
                if key != "spot" and key not in {f"{cycle}_{n}_ATM_{s}" for n in (1,2) for s in ("CALL","PUT")}:
                    continue
                spot = key == "spot"
                stamps = times[:2] + times[3:] if spot else times
                data = {field: [25000] * len(stamps) for field in (dhan.SPOT_FIELDS if spot else dhan.OPTION_FIELDS)}
                data["timestamp"] = stamps
                response = data
                if not spot:
                    ce = key.endswith("CALL")
                    data["iv"] = [12] * 6 if ce else [14, 14, 14, 0, 14, 14]
                    if req["expiryCode"] == 2:
                        data["iv"] = [18] * 6
                    response = {"data": {"ce" if ce else "pe": data}}
                raw = json.dumps(dict(provider="Dhan", endpoint=endpoint, request=req, response=response)).encode()
                checks[key] = sha256(raw).hexdigest()
                archive.writestr(key + ".json", raw)
            archive.writestr("manifest.json", json.dumps({"sha256": checks}))
        inventory["files"].append({"name": path.name, "sha256": sha256(path.read_bytes()).hexdigest()})
    payload = chart.export(tmp_path, inventory)
    assert payload["series"] == {
        "NIFTY": [("2026-11-09", 18), ("2026-11-13", 13)],
        "BANKNIFTY": [("2026-11-09", 13), ("2026-11-13", 13)],
    }
    inventory["files"][0]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="window checksum"):
        chart.export(tmp_path, inventory)


def test_publisher_reads_only_the_pinned_daily_aggregate(tmp_path, monkeypatch):
    series = {s: [["2021-11-29", 13], ["2026-11-26", 14]] for s in chart.SYMBOL_SPEC}
    raw = json.dumps({"schema": chart.SCHEMA, "series": series}).encode()

    class Reader:
        def download(self, capture, path):
            assert capture.file_id == "verified-file"
            path.write_bytes(raw)

    monkeypatch.setenv("ATM_CHART_FILE_ID", "verified-file")
    monkeypatch.setenv("ATM_CHART_SHA256", sha256(raw).hexdigest())
    assert read_chart_history(Reader(), tmp_path) == series
    monkeypatch.setenv("ATM_CHART_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="checksum"):
        read_chart_history(Reader(), tmp_path)
    series["NIFTY"].reverse()
    raw = json.dumps({"schema": chart.SCHEMA, "series": series}).encode()
    with pytest.raises(ValueError, match="Invalid Dhan"):
        chart.load_chart_seed(raw, sha256(raw).hexdigest())


def test_daily_chart_prefers_captures_and_keeps_verified_seed_on_missed_or_invalid_capture():
    seed = {"NIFTY": [["2026-10-19", 74], ["2026-10-21", 17], ["2026-10-22", 15], ["2026-11-03", 18.5]]}
    def capture(day, expiry, front, nxt):
        return "NIFTY", dict(date=day, expiry=expiry, source="upstox_live", atm_iv_pct=front, next_iv_pct=nxt)
    series = daily_chart_history(seed, [
        capture("2026-10-19", "2026-10-27", 11, 12),
        capture("2026-10-21", "2026-10-27", 16, 14),
        capture("2026-10-27", "2026-10-27", 68, 18),
        capture("2026-11-03", "2026-11-03", 54, None),
        capture("2026-12-01", "2026-12-01", 50, None),
    ])
    assert series["NIFTY"] == [["2026-10-19", 74, "dhan_historical"],
                                ["2026-10-21", 16, "upstox_live"], ["2026-10-22", 15, "dhan_historical"],
                                ["2026-10-27", 18, "upstox_live"], ["2026-11-03", 18.5, "dhan_historical"]]
    assert series["BANKNIFTY"] == []


def test_pin_accepts_verified_saturday_sessions():
    rows = [["2024-01-20", 13], ["2025-02-01", 14]]
    series = {symbol: rows for symbol in chart.SYMBOL_SPEC}
    raw = json.dumps({"schema": chart.SCHEMA, "series": series}).encode()
    assert chart.load_chart_seed(raw, sha256(raw).hexdigest()) == series


def test_listed_calendar_covers_shifted_expiries_and_distinguishes_cycles():
    calendar = chart.listed_expiries()
    assert "2023-06-28" in calendar["BANKNIFTY"] and "2023-06-29" not in calendar["BANKNIFTY"]
    assert "2024-03-27" in calendar["BANKNIFTY"] and "2024-03-28" not in calendar["BANKNIFTY"]
    assert "2026-11-09" in calendar["NIFTY"] and "2026-11-09" not in calendar["BANKNIFTY"]
    assert all("2026-11-23" in dates for dates in calendar.values())
