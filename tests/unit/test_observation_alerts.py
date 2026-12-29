"""Distinguish missed observations, processed gaps and unverified runs."""
from datetime import datetime
from unittest.mock import Mock
import json

import pytest

from scripts import capture_health_issue as issue, retention_audit as audit


@pytest.mark.parametrize("time,phase", [("2026-12-29T06:58", "after"), ("2026-12-28T22:48", "before")])
def test_other_cron_green_without_observation_merits_one_dispatch(monkeypatch, time, phase):
    now = datetime.fromisoformat(time).replace(tzinfo=audit.IST)
    row = dict(id=42, status="completed", conclusion="success", event="schedule", run_attempt=1,
               path=audit.FLOW, head_repository={"full_name": audit.REPO}, head_branch="master",
               created_at=now.isoformat())
    calls = Mock()
    monkeypatch.setattr("subprocess.run", calls)
    records = []
    jobs = [row]

    def send(url, _):
        if "/runs?" in url:
            return {"workflow_runs": jobs}
        assert url.endswith(f"name=d1-{phase}-2026-12-23")
        return {"artifacts": records}

    audit.catchup(now, "fixture", send)
    assert calls.call_count == 1 and calls.call_args[0][0][-1] == "window="+phase
    records.append(dict(expired=False, name=f"d1-{phase}-2026-12-23", workflow_run={"id":42}))
    audit.catchup(now, "fixture", send)
    records.clear()
    row["status"] = "queued"
    audit.catchup(now, "fixture", send)
    row["status"] = "completed"
    jobs.append(dict(row, event="workflow_dispatch", display_title="D1 observation "+phase, id=43))
    audit.catchup(now, "fixture", send)
    assert calls.call_count == 1


@pytest.mark.parametrize("date,counts,conclusion,expected", [
    ("2026-12-28", "391/391, complete 390/391", "success", 0),
    ("2026-12-28", "390/391, complete 390/391", "success", 0),
    ("2026-12-27", "390/391, complete 390/391", "success", 1),
    ("2026-12-28", "390/391, complete 390/391", "failure", 1),
    ("2026-12-28", "390/391, complete 391/391", "success", 1),
    ("2026-12-28", "None/391, complete 390/391", "success", 1),
    ("2026-12-28", "390/391, complete 388/390", "success", 1),
])
def test_issue_stays_open_with_failed_or_verified_processing(tmp_path, monkeypatch, date, counts, conclusion, expected):
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/lab")
    monkeypatch.setenv("RECOVERY_DAY", "2026-12-28")
    monkeypatch.setenv("CHECK_OUTCOME", conclusion)
    report = tmp_path/"findings.json"
    alert = f"{date} MIDCPNIFTY incomplete evidence. Front IV {counts}. Keep gaps excluded."
    report.write_text(json.dumps([alert, "SENSEX D1 staging retention overdue."]))
    recorded = []

    def api(method, route, body=None, paginate=False):
        if method == "GET":
            return [[]]
        assert method == "POST"
        recorded.append(body["body"])
        return dict(number=5, state="open", assignees=[dict(login="owner")], body=body["body"])

    assert issue.main(["--recovery", "--report", str(report)], api=api) == expected
    assert alert in recorded[0] and "SENSEX D1 staging retention overdue" in recorded[0]
    assert ("Monitoring incomplete" in recorded[0]) == bool(expected)
    with pytest.raises(RuntimeError):
        issue.main(["--recovery", "--report", str(report)], api=lambda method, *a, **k: [[]] if method == "GET" else
                   dict(number=2, state="open", assignees=[], body=""))


def test_only_verified_bytes_can_be_skipped_and_later_backlogs_still_alert(monkeypatch):
    import hashlib
    import sqlite3
    from contextlib import closing
    from types import SimpleNamespace
    from scripts import archive_capacity, reconcile_snapshots as recovery

    with closing(sqlite3.connect(":memory:")) as conn:
        conn.row_factory = sqlite3.Row
        conn.executescript((archive_capacity.SCHEMAS / "buffer.sql").read_text())
        protected = recovery._PROTECTED_DAY + 60000
        start = protected - 60000 + 8 * 86400000
        sym = "EOD_NIFTY"

        def add(t):
            conn.execute("INSERT INTO chains VALUES (?,?,?,?,?,?)", (t, "exp", "NIFTY", t, t, b"y"))
            conn.execute("INSERT INTO books VALUES (?,?,?,?,?,?,?,?,?,?)",
                         (t, "exp", "NIFTY", t, t, 1, 1, 1, 1, b"x"))

        add(protected)
        pins = {}
        for table in ("chains", "books"):
            row = dict(conn.execute(f"SELECT * FROM {table}").fetchone())
            row["protected_body"] = row.pop("payload").hex().upper()
            pins[table] = (1, hashlib.sha256(json.dumps([row], sort_keys=True,
                                                        separators=(",", ":")).encode()).hexdigest())
        monkeypatch.setitem(recovery._PROTECTED, sym, pins)

        def read(name, sql, params):
            assert name == sym and sql.startswith("SELECT ")
            if "protected_body" in sql:
                assert params[-1] == 2 and "LIMIT ?" in sql
            return conn.execute(sql, params).fetchall()

        db = SimpleNamespace(read=read)
        assert recovery.staging_status(db, sym, start) == "unverified"
        add(start - 5 * 86400000)
        assert recovery.staging_status(db, sym, start) == "current"
        add(start - 6 * 86400000)
        assert recovery.staging_status(db, sym, start) == "overdue"
        conn.execute("DELETE FROM chains WHERE minute=?", [start - 6 * 86400000])
        conn.execute("DELETE FROM books WHERE minute=?", [start - 6 * 86400000])
        conn.execute("UPDATE books SET payload=X'41' WHERE minute=?", [protected])
        assert recovery.staging_status(db, sym, start) == "unverified"
        conn.execute("DELETE FROM books WHERE minute=?", [protected])
        assert recovery.staging_status(db, sym, start) == "unverified"
        add(protected + 60000)
        assert recovery.staging_status(db, sym, start) == "overdue"
