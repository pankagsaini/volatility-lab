"""Adversarial post-close tests. All exchange, quota and Drive observations are local."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import gzip
import hashlib
import json
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import archive_capacity as storage, import_replay_sessions as importer
from scripts import primary_archive as p, recover_archive_gaps as j

DAY = "2026-12-18"
EXP = "2026-12-29"
START = datetime.fromisoformat(DAY + "T09:15:00+05:30")
LATER = "2027-01-25"
GRID = {(EXP, k, kind, f"NSE_FO|{k+i}") for k in (100, 150) for i, kind in enumerate(("CE", "PE"))}


@pytest.mark.parametrize("remove", [EXP, LATER, "2027-02-23"])
def test_dated_catalogue_omissions_roll_and_first_use(remove):
    listed = [EXP, LATER, "2027-02-23"]
    current = [d for d in listed if d != remove]
    dated = [{"id": "listed/2026-12-17", "data": json.dumps(["2026-12-17", *listed])}]
    db = SimpleNamespace(read=lambda *_: dated)
    result = p.listing_review(db, "NIFTY", DAY, current, set(listed))
    assert result["pendingListingChanges"] == result["catalogueOmissions"] == [remove]
    # Both sources omit the same date. Yesterday still vetoes a green audit.
    assert p.listing_review(db, "NIFTY", DAY, current, set(current))["pendingListingChanges"] == [remove]
    assert not p.listing_review(db, "NIFTY", DAY, listed, set(listed))["pendingListingChanges"]
    dated.clear()
    result = p.listing_review(db, "NIFTY", DAY, current, set())
    assert result["unconfirmedExpiries"] == current and result["priorCatalogueUnavailable"]


def proof(periods):
    return importer.recovery_proof({"contracts": GRID, "listed": {EXP}}, periods)


def test_breaks_early_close_and_wrong_day():
    spans = [(START, START+timedelta(minutes=2)), (START+timedelta(hours=2), START+timedelta(hours=2, minutes=2))]
    assert j.index_window(DAY, proof(spans)) == ["09:15", "09:16", "11:15", "11:16"]
    assert j.index_window(DAY, proof([spans[0]])) == ["09:15", "09:16"]
    with pytest.raises(ValueError):
        j.index_window("2026-12-19", proof(spans))
    assert not j.index_window(DAY, {})


@pytest.mark.parametrize("fault", ["early", "empty", "hole", "postclose"])
def test_early_gap_cannot_release_options_before_the_session_is_published(monkeypatch, tmp_path, fault):
    window = j.index_window(DAY, proof([(START, START+timedelta(minutes=390))]))
    assert len(window) == 375 and window[-1] == "15:29"
    item = {"contract": {"kind": "index"}, "wanted": ["09:15"], "bars": {}, "empty": []}
    state = {"day": DAY, "indexWindow": window, "instruments": {"spot": item}}
    full = dict.fromkeys(window, [1])
    bad = {"09:15": [1]} if fault == "early" else None
    if fault in ("hole", "postclose"):
        bad = full.copy()
        del bad["12:05" if fault == "hole" else "15:29"]
        bad["15:45"] = [1]
    reply = Mock(side_effect=[bad, full])
    monkeypatch.setattr(j, "download", reply)
    with ThreadPoolExecutor(1) as pool:
        def fetch():
            j.recover(state, tmp_path/"data", "2026-12-19", pool, [1], set(), time.monotonic()+10, phase="index")
        fetch()
        fetch()
        assert reply.call_count == 1 and not state.get("historyReady")
        item["retryEmptyAfter"] = (datetime.now(j.IST)-timedelta(seconds=1)).isoformat()
        fetch()
    assert state["historyReady"] and item["bars"] == {"09:15": [1]}
    assert reply.call_count == 2


def test_full_session_grid_missing_one_side_strike_expiry_or_key():
    expected = importer.grid_digest(GRID, [EXP])
    assert expected and not importer.grid_digest(GRID, [EXP, LATER])
    assert not importer.grid_digest(GRID | {(EXP, 150, "CE", "NSE_FO|300")}, [EXP])
    assert not importer.recovery_proof({"contracts": GRID, "listed": {EXP}, "strikes": {(EXP, 200)}},
                                       [(START, START+timedelta(minutes=2))])["grid"]
    wanted = ["09:15", "09:16"]
    instruments = {key: dict(contract=dict(expiry=d, strike=k, kind=side), wanted=wanted)
                   for d, k, side, key in GRID}
    instruments["spot"] = dict(contract={"kind": "index"}, wanted=wanted)
    assert not j.unmapped_minutes(instruments, wanted, expected)
    for key in ["NSE_FO|150", "NSE_FO|151"]:
        instruments[key]["wanted"] = ["09:16"]
        assert j.unmapped_minutes(instruments, wanted, expected) == ["09:15"]
    assert j.unmapped_minutes(instruments, wanted, None) == wanted


def test_incomplete_inventory_then_repaired_checkpoint_without_reissuing_valid_calls(monkeypatch, tmp_path):
    from contextlib import nullcontext
    wanted = ["09:15"]
    p0 = proof([(START, START+timedelta(minutes=2))])
    receipt = dict(files=1, digest="first", coverage={"NIFTY": {"missingNativeRanges": wanted}},
                   recoveryProof={"NIFTY": p0})
    (tmp_path/"secondary-imports.json").write_text("{}")
    listing = [{"name": DAY+"_snapshot_091620_complete.json.gz"}]
    reader = SimpleNamespace(inventory=lambda *_: {DAY: listing})
    monkeypatch.setattr(j, "session_sources", lambda *_: nullcontext({"primary": reader}))
    def fetch(reader, day, folder, files):
        rows = []
        for k in ([100] if receipt["digest"] == "first" else [100, 150]):
            rows.append(dict(strike_price=k, underlying_key=j.SPOT_TOKENS["NIFTY"], expiry=EXP,
                             call_options={"instrument_key": f"NSE_FO|{k}"},
                             put_options={"instrument_key": f"NSE_FO|{k+1}"}))
        doc = dict(day=DAY, mode="snapshot", provider="Upstox", records=[dict(label="NIFTY|"+EXP, data=rows)])
        path = Path(folder)/files[0]["name"]
        path.write_bytes(gzip.compress(j.encode(doc)))
        return [path]
    monkeypatch.setattr(j, "fetch_captures", fetch)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat("2026-12-19T07:20:00+05:30")
    monkeypatch.setattr(j, "datetime", Clock)
    reply = Mock(return_value={"09:15": [1], "09:16": [2]})
    monkeypatch.setattr(j, "download", reply)
    output = tmp_path/"output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    store = Mock()
    store.finished.return_value = False
    store.write.side_effect = j.save
    def run():
        (tmp_path/"primary-imports.json").write_text(json.dumps({DAY: receipt}))
        output.write_text("")
        j.run(tmp_path, DAY, store=store)
        return output.read_text()
    assert "history-v5-incomplete" in run()
    assert reply.call_count == 3
    store.finish.assert_not_called()
    receipt["digest"] = "repaired"
    assert "checked=" in run()
    assert reply.call_count == 6  # A fresh index watermark and two newly identified options.
    store.finish.assert_called_once()
    assert "checked=" in run() and reply.call_count == 6


@pytest.mark.parametrize("symbol,peak,allocated", [
    ("NIFTY", 59_613_180, 430_000_000),
    ("SENSEX", 56_176_640, 445_000_000),
    ("NIFTY", 50_000_000, 440_000_000),
    ("NIFTY", 50_000_000, 439_999_999),
])
def test_delayed_cleanup_reserves_one_more_session(symbol, peak, allocated):
    prior = {"peakBufferBytes": peak, "bufferBytes": allocated}
    row, warnings = storage.project(symbol, 2_300_000, allocated, (901_120, 30_000_000), prior)
    expected = allocated + (peak * 6 + 4) // 5
    assert row["rollingBytes"] == expected
    assert bool(warnings) == (expected >= 500_000_000)


def test_buffer_and_permanent_limits_are_independent():
    base = (900_000, 59_613_180)
    row, warnings = storage.project("NIFTY", 2_300_000, 144_752_640, base, {})
    assert not warnings and row["rollingBytes"] == 429_214_896
    for sample, expected in [((2_000_000, 1), "annual"), ((1, 70_000_000), "rolling")]:
        _, warnings = storage.project("NIFTY", 1, 1, sample, {})
        assert len(warnings) == 1 and expected in warnings[0]
    _, warnings = storage.project("NIFTY", 2_300_000, 144_752_640, base, {"databaseBytes": 1, "bufferBytes": 1})
    assert len(warnings) == 2
    with pytest.raises(ValueError):
        storage.project("NIFTY", 0, 100, base, {})


def test_dated_capacity_is_authenticated_and_competing_writes_count(tmp_path):
    data = gzip.compress(j.encode(dict(day="2026-12-17", schema=1, capacity={"driveUsageBytes": 50})))
    key = "2026-12-17-report-"+hashlib.sha256(data).hexdigest()+".json.gz"
    archive = SimpleNamespace(files={key: {"id": "test", "size": len(data)}}, path=tmp_path,
                              mirror=SimpleNamespace(_download_file=lambda _, f: f.write_bytes(data)))
    prior = storage.previous(archive, DAY)
    result = {}
    assert storage.drive(result, {"usage": 1050, "limit": 200000}, 50, prior)
    assert result["driveStressBytes"] == 365000
    assert not storage.drive({}, {"usage": 10, "limit": 400000}, 50, result)
    data += b"x"
    with pytest.raises(ValueError, match="hash"):
        storage.previous(archive, DAY)
