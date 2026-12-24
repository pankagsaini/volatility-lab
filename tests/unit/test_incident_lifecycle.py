"""Verify incident classification without contacting a broker or hosted database."""
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import gzip
import sqlite3
from types import SimpleNamespace

import pytest

from scripts import archive_capacity, continuity, reconcile_snapshots as recovery

DAY = "2026-12-22"
START = datetime.fromisoformat(DAY+"T09:15:00+05:30")
END = START+timedelta(minutes=390)
WINDOWS = {ex: [(START, END)] for ex in ("NFO", "BFO")}


def snapshot():
    rows = {sym: dict(expectedMinutes=391, frontAvailable=391, completeSnapshotMinutes=391,
                      verifiedArchive=f"{DAY}-{sym}-verified-{'c'*64}.json.gz",
                      primaryPack=f"{DAY}-{sym}-desk-{'d'*64}.json.gz")
            for sym in recovery.KEYS}
    rows["NIFTY"].update(frontAvailable=390, completeSnapshotMinutes=390, missingFrontIV=["15:25"])
    return dict(day=DAY, through=None, schema=1, indices=rows, source="cloudflare",
                primaryMarks=dict.fromkeys(rows, {}))


def test_repeat_requires_exact_readback_and_keeps_gap(tmp_path):
    prior = snapshot()
    data = gzip.compress(recovery.encode(prior))
    name = DAY+"-report-"+sha256(data).hexdigest()+".json.gz"
    archive = SimpleNamespace(path=tmp_path, files={}, mirror=SimpleNamespace(
        _download_file=lambda _, path: path.write_bytes(data)))
    report = snapshot()
    assert not recovery.review_gap(report, archive, WINDOWS)
    archive.files[name] = {"size":len(data), "id":"test"}
    other = deepcopy(report)
    other["indices"]["SENSEX"]["primaryPack"] = f"{DAY}-SENSEX-desk-{'a'*64}.json.gz"
    assert not recovery.review_gap(other, archive, WINDOWS)
    assert recovery.review_gap(report, archive, WINDOWS)
    assert report.pop("recordedGaps") == {"NIFTY":["15:25"]}
    assert report == prior
    data += b"x"
    with pytest.raises(ValueError):
        recovery.review_gap(report, archive, WINDOWS)


@pytest.mark.parametrize("change", [
    {"missingFrontIV":["15:15"]}, {"missingFrontIV":["15:45"]}, {"missingFrontIV":["09:15"]},
    {"missingFrontIV":["09:14"]}, {"missingFrontIV":["10:22–11:19"]},
    {"completeSnapshotMinutes":389}, {"frontAvailable":389}, {"missingBackupIVReceipts":["15:25"]},
    {"expectedMinutes":390}, {"rejectedQuoteGroups":1}, {"verifiedArchive":"invalid"},
    {"incompleteChains":["15:25"]}, {"missingOptionBookMinutes":["15:25"]},
])
def test_unresolved_and_protected_fail_closed(change):
    report = snapshot()
    report["indices"]["NIFTY"].update(change)
    assert recovery.isolated_gap(report, WINDOWS) is None


def test_no_cross_index_or_partial_clearance():
    report = snapshot()
    report["indices"]["SENSEX"].update(frontAvailable=390, completeSnapshotMinutes=390, missingFrontIV=["15:27"])
    assert recovery.isolated_gap(report, WINDOWS) is None
    del report["indices"]["SENSEX"]
    assert recovery.isolated_gap(report, WINDOWS) is None
    assert recovery.isolated_gap(dict(snapshot(), through="14:30"), WINDOWS) is None


def test_repeat_does_not_clear_two_gaps_or_hide_changed_evidence(monkeypatch):
    report = snapshot()
    row = report["indices"]["NIFTY"]
    row.update(frontAvailable=389, completeSnapshotMinutes=389, missingFrontIV=["15:12", "15:23"])
    previous = deepcopy(report)
    monkeypatch.setattr(archive_capacity, "latest_report", lambda *args, **kwargs: previous)
    assert not recovery.review_gap(report, None, WINDOWS)
    assert report.pop("repeatedFrontGaps") == {"NIFTY": ["15:12","15:23"]}
    assert "recordedGaps" not in report
    for clocks in (["15:12", "15:14"], ["15:12", "15:13"], ["15:12", "15:15"], ["15:12", "15:12"]):
        row["missingFrontIV"] = clocks
        assert not recovery.review_gap(report, None, WINDOWS)
        assert "repeatedFrontGaps" not in report
    assert recovery.isolated_gap(report, WINDOWS, repeat=True) is None


def test_dispatch_limit_resets_per_session():
    since = END + timedelta(minutes=32)
    def run(when, event="workflow_dispatch"):
        return dict(event=event, created_at=when.isoformat())
    runs = [run(END), run(since, "schedule"), run(since)]
    assert continuity.snapshot_budget(runs, since)
    runs.append(run(since+timedelta(hours=1)))
    assert not continuity.snapshot_budget(runs, since)
    assert continuity.snapshot_budget(runs, since+timedelta(days=1))


def test_legacy_rows_do_not_mask_overdue_rows_or_trigger_deletion():
    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript((archive_capacity.SCHEMAS / "buffer.sql").read_text())
        start = recovery.minute(START.replace(hour=0, minute=0))
        old = start - 6 * 86400000
        eligible = start - 5 * 86400000
        for t in (old, eligible):
            conn.execute("INSERT INTO chains VALUES (?,?,?,?,?,?)", (t,"exp","NIFTY",t,t,b"x"))
            conn.execute("INSERT INTO books VALUES (?,?,?,?,?,?,?,?,?,?)", (t,"exp","NIFTY",t,t,1,1,1,1,b"x"))
        def read(name, sql, params):
            plan = [r[-1] for r in conn.execute("EXPLAIN QUERY PLAN "+sql, params)]
            assert sum("SEARCH" in r and "minute>?" in r for r in plan) == 2
            return conn.execute(sql, params).fetchall()
        db = SimpleNamespace(read=read)
        assert recovery.staging_status(db, "EOD_NIFTY", start) == "protected legacy rows"
        assert recovery.staging_status(db, "EOD_NIFTY", start+86400000) == "overdue"
        assert conn.total_changes == 4
        conn.execute("DELETE FROM books WHERE minute=?", [eligible])
        assert recovery.staging_status(db, "EOD_NIFTY", start) == "unverified"
