"""Source and publication boundaries for the historical Dhan chart."""
from datetime import date, datetime
from hashlib import sha256
import json
import zipfile

import pytest

from scripts import dhan_chart_history as chart
from scripts import dhan_options_downloader as dhan
from scripts.publish_chart_history import read_chart_history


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
             for stamp in ("10T15:15", "09T15:14", "11T15:15", "12T15:15", "13T15:15")]
    for symbol, (cycle, _, _) in chart.SYMBOL_SPEC.items():
        path = tmp_path / f"{symbol}_{start}_{end}.zip"
        checks = {}
        with zipfile.ZipFile(path, "w") as archive:
            for key, endpoint, req in dhan.series(symbol, start, end, False):
                if key not in {"spot", cycle + "_1_ATM_CALL", cycle + "_1_ATM_PUT"}:
                    continue
                spot = key == "spot"
                stamps = times[:2] + times[3:] if spot else times
                data = {field: [25000] * len(stamps) for field in (dhan.SPOT_FIELDS if spot else dhan.OPTION_FIELDS)}
                data["timestamp"] = stamps
                response = data
                if not spot:
                    ce = key.endswith("CALL")
                    data["iv"] = [12] * 5 if ce else [14, 14, 14, 0, 14]
                    response = {"data": {"ce" if ce else "pe": data}}
                raw = json.dumps(dict(provider="Dhan", endpoint=endpoint, request=req, response=response)).encode()
                checks[key] = sha256(raw).hexdigest()
                archive.writestr(key + ".json", raw)
            archive.writestr("manifest.json", json.dumps({"sha256": checks}))
        inventory["files"].append({"name": path.name, "sha256": sha256(path.read_bytes()).hexdigest()})
    payload = chart.export(tmp_path, inventory)
    assert payload["series"] == {s: [("2026-11-13", 13)] for s in chart.SYMBOL_SPEC}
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

    monkeypatch.setenv("DHAN_CHART_FILE_ID", "verified-file")
    monkeypatch.setenv("DHAN_CHART_SHA256", sha256(raw).hexdigest())
    assert read_chart_history(Reader(), tmp_path) == series
    monkeypatch.setenv("DHAN_CHART_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="checksum"):
        read_chart_history(Reader(), tmp_path)
    series["NIFTY"].reverse()
    raw = json.dumps({"schema": chart.SCHEMA, "series": series}).encode()
    with pytest.raises(ValueError, match="Invalid Dhan"):
        chart.load_chart_seed(raw, sha256(raw).hexdigest())
