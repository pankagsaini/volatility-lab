from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
import base64
import hashlib
import json

import pytest
from scripts import continuity as ops, publication_backup as backup

NOW = datetime(2026, 12, 14, 18, 30, tzinfo=ops.IST)


def test_disabled_and_out_of_scope(monkeypatch):
    command = Mock()
    monkeypatch.setattr(ops, "command", command)
    monkeypatch.setattr(ops.watch, "api", Mock(side_effect=[
        {"state": "disabled_manually"}, {"state": "disabled_inactivity"}, {"state": "active"}]))
    assert not ops.enabled(ops.PAGES)
    assert ops.enabled(ops.SNAPSHOTS)
    command.assert_called_once_with(ops.SNAPSHOTS, "enable")
    with pytest.raises(ValueError):
        ops.enabled("dhan-options-backfill.yml")
    with pytest.raises(ValueError):
        ops.enabled("expiry-iv.yml")


def test_runs_and_cooldowns():
    assert ops.page_cutoff(NOW).hour == 17
    assert ops.page_cutoff(NOW.replace(hour=8, minute=31)).hour == 20
    def due(minutes, status="completed", result="success"):
        stamp = (NOW - minutes * ops.MINUTE).isoformat()
        return ops.due([dict(status=status, created_at=stamp, updated_at=stamp, conclusion=result)],
                       NOW, NOW - ops.HOUR, 15 * ops.MINUTE)
    assert due(61) and not due(58)
    assert not due(95, "in_progress") and not due(120, "queued")
    assert not due(10, result="failure") and due(30, result="failure")


def test_five_index_evidence_and_gaps():
    day = NOW.date().isoformat()
    expected = {"NFO": NOW, "BFO": NOW}
    receipts = {g: {day: {"digest": "hash", "coverage": {s: {"missingNativeRanges": []} for s in group}}}
                for g, group in ops.GROUPS.items()}
    missing, rows, gaps = ops.coverage_audit(expected, receipts)
    assert not missing and not gaps and len(rows) == 5
    receipts["primary"][day]["coverage"]["NIFTY"]["missingNativeRanges"] = ["09:32"]
    receipts["secondary"][day]["pendingDailyClose"] = ["SENSEX"]
    missing, rows, gaps = ops.coverage_audit(expected, receipts)
    assert missing == {(day, "SENSEX")} and len(rows) == 4
    assert gaps == {day: {"NIFTY": "hash"}}


def test_expiry_hints_never_include_secrets():
    def token(days):
        exp = int((NOW + timedelta(days=days)).timestamp())
        return "private." + base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode() + ".private-sentinel"
    assert not ops.credential_alerts(NOW, {"UPSTOX_ANALYTICS_TOKEN": token(90)})
    result = ops.credential_alerts(NOW, {"UPSTOX_ANALYTICS_TOKEN": token(10),
                                         "DRIVE_EXPIRES_ON":"2026-12-28"})
    assert len(result) == 2 and "private-sentinel" not in str(result) and "private." not in str(result)
    assert ops.credential_alerts(NOW, {"UPSTOX_ANALYTICS_TOKEN":"opaque"})


def seed(root):
    for name in backup.FILES:
        p = root / name
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_bytes(b'{"day":1}')
    (root / backup.FILES[2]).write_text(hashlib.sha256(b'{"day":1}').hexdigest())


def test_private_rotation_readback_and_cold_restore(tmp_path):
    root = tmp_path / "runner"
    seed(root)
    blobs, index = {}, {}
    mirror = Mock(history_id="private")
    mirror._list_children.return_value = index
    def upload(folder, path, mime, children):
        raw = blobs[path.name] = path.read_bytes()
        item = index[path.name] = {"size":len(raw), "md5Checksum":hashlib.md5(raw).hexdigest(),
                                    "id":path.name, "modifiedTime":"2026-12-14"}
        return item
    mirror._upload_file.side_effect = upload
    mirror._download_file.side_effect = lambda name, dest: dest.write_bytes(blobs[name])
    backup.sync("save", root, mirror, tmp_path, NOW)
    assert list(blobs) == ["publication-0.json.gz"]
    index["publication-1.json.gz"] = dict(index["publication-0.json.gz"], id="bad", modifiedTime="2026-12-15")
    blobs["bad"] = b"corrupt"
    cold = tmp_path / "cold"
    backup.sync("restore", cold, mirror, tmp_path, NOW)
    assert backup.pack(root) == backup.pack(cold)
    (cold / backup.FILES[0]).write_bytes(b'{"day":2}')
    backup.sync("restore", cold, mirror, tmp_path, NOW)
    assert (cold / backup.FILES[0]).read_bytes() == b'{"day":2}'
    (root / backup.FILES[1]).write_bytes(b'{"day":3}')
    with pytest.raises(ValueError):
        backup.pack(root)
    with pytest.raises(ValueError):
        backup.restore(cold, {"../leak": b"{}"})
    blobs["publication-0.json.gz"] = b"bad"
    with pytest.raises(ValueError):
        backup.sync("restore", cold, mirror, tmp_path, NOW)


def test_production_check_integrates_with_watchdog(tmp_path, monkeypatch):
    monkeypatch.setattr(ops, "domain_alerts", lambda now: [])
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr(ops, "datetime", Clock)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(ops, "credential_alerts", lambda *args: [])
    monkeypatch.setenv("UPSTOX_ANALYTICS_TOKEN", "fixture")
    monkeypatch.setattr(ops, "enabled", lambda name, *, repair: True)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    monkeypatch.setenv("AFTER_PUBLICATION", "false")
    monkeypatch.setenv("ARCHIVE_CATCHUP", "success")
    monkeypatch.setenv("CLOUDFLARE_DISPATCH", "false")
    monkeypatch.setattr(ops, "sessions", lambda day: {"BFO": [], "NFO":[]})
    monkeypatch.setattr(ops, "targets", lambda now, calendar: (None, {}))
    live = {"sessions": []}
    monkeypatch.setattr(ops, "coverage_audit", lambda *args: (set(), live["sessions"], {}))
    monkeypatch.setattr(ops, "fetch", lambda url: (
        {"schema": 1, "years": {}, "verified_through": 2026, "checked_at": NOW.isoformat()}
        if url.endswith("exchange-calendar.json") else live))
    receipts = {g: {f"2026-12-{n:02}": {"exchangeClosed": True} for n in range(4, 8)} for g in ops.GROUPS}
    monkeypatch.setattr(ops.watch, "receipt", lambda group: receipts[group])
    def api(path, **kwargs):
        if "event=workflow_dispatch" in path:
            return {"workflow_runs":[dict(display_title="Cloudflare backup", status="completed", actor={"login":ops.SCHEDULER}, run_attempt=1,
                                          conclusion="success", created_at=NOW.isoformat())]}
        if "artifacts" in path:
            return {"artifacts":[dict(name="verified-publication-backup", expired=False, workflow_run={"head_branch":"master"}, created_at=NOW.isoformat())]}
        if "cache" in path:
            return {"active_caches_size_in_bytes": 4000}
        return {"sessions":[]}
    monkeypatch.setattr(ops.watch, "api", api)
    monkeypatch.setattr(ops.watch, "runs", lambda name: [{"display_title":"Cloudflare backup", "created_at":NOW.isoformat()}]
                        if name == "capture-health.yml" else
                        [dict(id=1, status="completed", conclusion="success",
                              created_at=(NOW - timedelta(hours=5)).isoformat(), updated_at=(NOW - timedelta(hours=5)).isoformat())]
                        if name == ops.PAGES else [])
    called = Mock()
    monkeypatch.setattr(ops, "command", called)
    assert ops.main() == 0
    assert [call.args[0] for call in called.call_args_list] == [ops.PAGES]
    assert json.loads((tmp_path / "continuity.json").read_bytes()) == []
    with monkeypatch.context() as scope:
        output = tmp_path / "calendar_output"
        scope.setenv("GITHUB_OUTPUT", str(output))
        scope.setenv("GROUP_PUBLIC_READS", "true")
        scope.setattr(ops, "fetch", Mock(side_effect=ops.publication.Unavailable("exchange-calendar.json")))
        assert ops.main(report_only=True) == 0
        assert output.read_text().strip() == "publication_interrupted=true"
        assert json.loads((tmp_path / "continuity.json").read_bytes()) == []
        scope.setattr(ops, "fetch", Mock(side_effect=ValueError("Invalid document")))
        assert ops.main(report_only=True) == 1
        assert "Exchange calendar could not be verified" in (tmp_path / "continuity.json").read_text()
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_run")
    monkeypatch.setenv("ARCHIVE_CATCHUP", "failure")
    called.reset_mock()
    assert ops.main() == 1
    called.assert_not_called()
    assert "catch-up failed" in (tmp_path / "continuity.json").read_text()
    monkeypatch.setenv("ARCHIVE_CATCHUP", "success")
    monkeypatch.setenv("AFTER_PUBLICATION", "true")
    assert ops.main() == 0
    called.assert_not_called()
    close = NOW.replace(hour=15, minute=45)
    monkeypatch.setattr(ops, "sessions", lambda day: {"NFO": [(NOW.replace(hour=9, minute=15), close)]})
    monkeypatch.setattr(ops, "targets", lambda now, calendar: (None, {"NFO": close}))
    live["sessions"] = [dict(symbol="FINNIFTY", date=str(NOW.date()), coverage=dict(
        expectedMinutes=391, nativeMinutes=391, nativePoints=391, atmTradePairs=3, atmBookPairs=385))]
    assert ops.main(report_only=True) == 0
    assert "FINNIFTY" in (tmp_path / "continuity.json").read_text()
    live["sessions"] = []
    receipts["secondary"]["2026-12-04"] = {"digest": None, "missing": ["FINNIFTY"]}
    assert ops.main(report_only=True) == 0
    alert, = json.loads((tmp_path / "continuity.json").read_bytes())
    assert "secondary" in alert and "2026-12-04" in alert
    receipts["secondary"]["2026-12-04"] = {"digest": "verified"}
    assert ops.main(report_only=True) == 0
    assert json.loads((tmp_path / "continuity.json").read_bytes()) == []
    monkeypatch.setenv("AFTER_PUBLICATION", "false")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    called.side_effect = RuntimeError
    assert ops.main(report_only=True) == 1
    assert "Could not dispatch" in (tmp_path / "continuity.json").read_text()
    called.side_effect = None
    monkeypatch.setattr(ops.watch, "receipt", Mock(side_effect=OSError))
    assert ops.main(report_only=True) == 1
    assert "could not be verified" in (tmp_path / "continuity.json").read_text()


def test_stalled_jobs_and_failed_attempts_remain_visible_during_retry():
    queued = dict(created_at=(NOW - 2 * ops.HOUR).isoformat(), status="queued", conclusion=None)
    failed = dict(status="completed", conclusion="failure")
    for name in ops.ACTIVE:
        assert ops.run_alerts(name, [dict(failed, conclusion="timed_out")], NOW)
        alerts = ops.run_alerts(name, [queued, failed, failed], NOW)
        assert any("Consecutive" in item for item in alerts)
        assert any("overdue" in item for item in alerts) == (ops.MAX_AGE[name] <= 2 * ops.HOUR)
        assert not ops.run_alerts(name, [dict(failed, conclusion="success", updated_at=NOW.isoformat()), failed], NOW)


def test_only_real_cloudflare_dispatches_count():
    job = dict(display_title="Cloudflare backup", status="completed", conclusion="success",
               actor={"login":ops.SCHEDULER}, run_attempt=1, created_at=NOW.isoformat())
    assert not ops.scheduler_alerts(NOW, [job])
    assert ops.scheduler_alerts(NOW, [dict(job, display_title="Notification test"), dict(job, conclusion="cancelled")])
    assert ops.scheduler_alerts(NOW + 4 * ops.HOUR, [job])
    assert ops.scheduler_alerts(NOW, [dict(job, conclusion="failure")])
    assert not ops.scheduler_alerts(NOW, [dict(job, conclusion="failure"), job])
    assert ops.scheduler_alerts(NOW, [dict(job, actor={"login":"manual"}), dict(job, run_attempt=2)])
    assert ops.scheduler_alerts(NOW - ops.HOUR, [job])


def test_renewal_deadlines_and_recovery(monkeypatch):
    now = NOW.replace(year=2027, month=10)
    monkeypatch.setattr(ops, "tls_expiry", lambda host: now + timedelta(days=10 if host.startswith("www") else 20))
    monkeypatch.setattr(ops, "fetch", lambda url: dict(ldhName=ops.DOMAIN, events=[
        {"eventAction":"expiration", "eventDate":"2027-11-07T17:22:17Z"}]))
    alerts = ops.domain_alerts(now)
    assert len(alerts) == 2 and "www." in alerts[0] and "2027-11-07" in alerts[1]
    monkeypatch.setattr(ops, "tls_expiry", Mock(side_effect=OSError))
    monkeypatch.setattr(ops, "fetch", Mock(side_effect=ValueError))
    assert len(ops.domain_alerts(now)) == 3
    monkeypatch.setattr(ops, "tls_expiry", lambda host: now + timedelta(days=85))
    monkeypatch.setattr(ops, "registration_expiry", lambda: now.date() + timedelta(days=360))
    assert not ops.domain_alerts(now)


def test_older_work_requires_an_unexpired_full_sweep_receipt(monkeypatch):
    def artifact(n):
        return {"workflow_run":{"id": n}, "expired":False}
    pending = artifact(2)
    def api(path):
        return {"artifacts":[pending] if "pending" in path else [artifact(1), artifact(42)]}
    monkeypatch.setattr(ops.watch, "api", api)
    history = [{"id": n, "status":"completed"} for n in (3, 2, 1)]
    assert ops.backlog_pending(history)
    assert not ops.backlog_pending([{"id":42, "status":"completed"}, *history])
    pending["expired"] = True
    assert not ops.backlog_pending(history)



def test_actions_api_capacity_uses_job_identity(monkeypatch):
    read = Mock(side_effect=[json.dumps({"resources":{"core":{"limit":1000, "remaining":n}}})
                             for n in (201, 200)])
    monkeypatch.setattr(ops.subprocess, "check_output", read)
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert not ops.api_budget()
    read.assert_not_called()
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert not ops.api_budget()
    assert ops.api_budget()
    read.assert_called_with(["gh", "api", "rate_limit"], timeout=25)

def test_optional_token_requires_real_candle_evidence(monkeypatch):
    assert ops.credential_alerts(NOW, {}) == []
    day = NOW.date()
    source = Mock(return_value={"status":"success", "data":{"candles":[[NOW.isoformat(), 1, 1, 1, 1, 0, 0]]}})
    monkeypatch.setattr(ops, "fetch", source)
    ops.probe_candles(day, day + timedelta(days=1))
    assert source.call_args.args[0].endswith(f"/minutes/1/{day}/{day}")
    with pytest.raises(ValueError):
        ops.probe_candles(day - timedelta(days=1), day)
    source.return_value = {"status":"success", "data":{"candles":[]}}
    with pytest.raises(ValueError):
        ops.probe_candles(day, day)


def test_overnight_history_delay_does_not_impersonate_a_failed_monitor(monkeypatch):
    day = NOW.date()
    morning = (NOW + timedelta(days=1)).replace(hour=7, minute=15)
    source = Mock(return_value={"status": "success", "data": {"candles": []}})
    monkeypatch.setattr(ops, "fetch", source)
    for h, m in [(0, 11), (3, 41), (6, 26), (7, 14)]:
        assert ops.candle_alerts(day, morning.replace(hour=h, minute=m)) == []
    source.assert_not_called()
    assert "returned no candles" in ops.candle_alerts(day, morning)[0]
    source.return_value["data"]["candles"] = [[NOW.isoformat(), 1, 1, 1, 1, 0, 0]]
    assert ops.candle_alerts(day, morning) == []
    assert ops.candle_alerts(day, NOW) == []
    assert "/intraday/" in source.call_args.args[0]
    source.return_value = {"status": "error", "data": {"candles": []}}
    with pytest.raises(ValueError):
        ops.candle_alerts(day, morning)
    source.side_effect = OSError
    with pytest.raises(OSError):
        ops.candle_alerts(day, morning)


def test_calendar_deadline_and_recovery():
    data = {"schema": 1, "years": {}, "verified_through": 2026, "checked_at": NOW.isoformat()}
    assert not ops.calendar_alerts(NOW, data)
    assert "stale" in ops.calendar_alerts(NOW + 37 * ops.HOUR, data)[0]
    deadline = NOW.replace(day=24, hour=0)
    data["checked_at"] = deadline.isoformat()
    assert "2027" in ops.calendar_alerts(deadline, data)[0]
    data.update(verified_through=2027, years={"2027": {"muhurat": "2027-11-07"}})
    assert not ops.calendar_alerts(deadline, data)
    assert "conflict" in ops.calendar_alerts(deadline, dict(data, review_years=[2027]))[0]
    day = deadline.replace(year=2027, month=11, day=7, hour=10)
    data["checked_at"] = day.isoformat()
    assert "Muhurat" in ops.calendar_alerts(day, data)[0]
    data["dated_nfo"] = {"2027-11-07": [800, 860]}
    assert not ops.calendar_alerts(day, data)


def test_daily_quality_names_the_measured_expiry_and_keeps_real_alerts():
    coverage = dict(expectedMinutes=391, nativeMinutes=390, nativePoints=390,
                    atmTradePairs=0, atmBookPairs=0, pairedExpiry="2026-12-15")
    row = dict(symbol="FINNIFTY", date=NOW.date().isoformat(), coverage=coverage)
    issues = ops.replay_quality({"NFO": NOW}, [row])
    assert len(issues) == 2 and all("2026-12-15" in issue for issue in issues)
    coverage.update(atmTradePairs=390, atmBookPairs=390)
    assert not ops.replay_quality({"NFO": NOW}, [row])
    coverage.update(pairedExpiry="2026-12-99")
    assert "invalid coverage expiry" in ops.replay_quality({"NFO": NOW}, [row])[0]


def test_public_recovery_and_paired_evidence_are_distinct(tmp_path, monkeypatch):
    summary = tmp_path / "report"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    coverage = dict(expectedMinutes=391, nativeMinutes=389, candleOnlyMinutes=1,
                    nativePoints=390, atmTradePairs=1, atmBookPairs=390, atmTradePairsAt0922=0)
    row = dict(symbol="SENSEX", date=NOW.date().isoformat(), expiry="2026-12-17",
               coverageByExpiry={"2026-12-17": coverage})
    assert ops.replay_quality({"BFO": NOW}, [row])
    output = summary.read_text(encoding="utf8")
    assert "1 candle-only, 1 unresolved" in output and "trade pairs 1/390" in output
    coverage["atmTradePairs"] = 390
    assert not ops.replay_quality({"BFO": NOW}, [row])
    coverage["unresolvedMinutes"] = 0
    assert ops.replay_quality({"BFO": NOW}, [row])


@pytest.mark.parametrize("change", [
    dict(nativeMinutes=1, nativePoints=1, atmTradePairs=1, atmBookPairs=1),
    dict(nativeMinutes=390, missingNativeRanges=["15:15"]),
    dict(nativeMinutes=388, missingBookRanges=["15:14-15:16"]),
    dict(bookAtClose=False),
])
def test_replay_lost_schedule_or_protected_snapshot_alerts(change):
    coverage = dict(expectedMinutes=391, nativeMinutes=391, nativePoints=391, atmTradePairs=391, atmBookPairs=391)
    row = dict(symbol="NIFTY", date=str(NOW.date()), coverage=coverage)
    assert not ops.replay_quality({"NFO": NOW}, [row])
    coverage.update(change)
    assert ops.replay_quality({"NFO": NOW}, [row])


@pytest.mark.parametrize("opened,closed,mark,unprotected", [
    ("09:15","15:45","15:15","15:30"),
    ("13:45","14:45","14:30","14:15"),
    ("18:00","19:00","18:00","18:45"),
])
def test_protected_exit_follows_collector_clock(opened,closed,mark,unprotected):
    def at(hhmm):
        hour, minute = map(int,hhmm.split(":"))
        return NOW.replace(hour=hour,minute=minute)
    count = int((at(closed)-at(opened))/ops.MINUTE)+1
    row = dict(symbol="SENSEX", date=str(NOW.date()), coverage=dict(
        nativeMinutes=count-1,expectedMinutes=count,nativeClose=True,bookAtClose=True,
        missingBookRanges=[mark]))
    assert "protected" in ops.replay_quality({"BFO":at(closed)},[row],{"BFO":at(opened)})[0]
    row["coverage"]["missingBookRanges"] = [unprotected]
    assert not ops.replay_quality({"BFO":at(closed)},[row],{"BFO":at(opened)})


def test_finnifty_stale_trades_do_not_imply_a_book_outage(capsys):
    coverage = dict(expectedMinutes=391, nativeMinutes=389, nativePoints=389,
                    atmTradePairs=90, atmBookPairs=389)
    row = dict(symbol="FINNIFTY", date=str(NOW.date()), coverage=coverage)
    issues = ops.replay_quality({"NFO": NOW}, [row])
    assert len(issues) == 1 and "fresh ATM trades" in issues[0]
    assert "sized book pairs 389/389" in issues[0]
    coverage.update(nativeClose=True, bookAtClose=True, atmTradePairs=144, atmBookPairs=387)
    assert not ops.replay_quality({"NFO": NOW}, [row])
    assert "no implied fills" in capsys.readouterr().out
    for trades, books in ((0, 387), (1, 387), (144, 361), (390, 387)):
        coverage.update(atmTradePairs=trades, atmBookPairs=books)
        assert ops.replay_quality({"NFO": NOW}, [row])
    coverage.update(atmTradePairs=389, atmBookPairs=90)
    issues = ops.replay_quality({"NFO": NOW}, [row])
    assert len(issues) == 1 and "fresh sized ATM books" in issues[0]


def test_after_migration_missing_quote_identity_or_counts_are_actionable():
    close = NOW.replace(year=2026, month=12, day=29)
    coverage = dict(expectedMinutes=391, nativeMinutes=391, nativePoints=375, atmTradePairs=360,
                    atmBookPairs=375, atmTradePairsAt0922=1, pairedExpiry="2026-12-29")
    for symbol in ("NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY"):
        row = dict(symbol=symbol, date=str(close.date()), coverage=coverage)
        expected = dict(BFO=close, NFO=close)
        assert not ops.replay_quality(expected, [row])
        for change in (dict(pairedExpiry=None), dict(pairedExpiry="2026-12-28"),
                       dict(nativePoints=None), dict(nativePoints=392), dict(atmTradePairsAt0922=2),
                       dict(atmTradePairsAt0922=True), dict(atmBookPairs=10)):
            assert ops.replay_quality(expected, [dict(row, coverage=dict(coverage, **change))])
