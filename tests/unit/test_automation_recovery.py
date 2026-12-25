"""Offline fixtures for bounded D1 and EOD monitoring."""
from datetime import date, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import capture_health_issue as issue, continuity as ops, retention_audit as audit

TARGET = date(2026, 12, 18)
BEFORE = datetime(2026, 12, 23, 22, 42, tzinfo=audit.IST)
AFTER = datetime(2026, 12, 24, 6, 57, tzinfo=audit.IST)


def test_failed_receipt_and_one_valid_fallback(tmp_path, monkeypatch):
    failed = dict(id=11, path=audit.FLOW, head_repository=dict(full_name=audit.REPO),
                  head_branch='master', event='schedule', run_attempt=1,
                  created_at=BEFORE.isoformat(), conclusion='failure')
    runs = [failed]
    output = tmp_path/'output'
    monkeypatch.setenv('GITHUB_OUTPUT', str(output))
    monkeypatch.setenv('GITHUB_EVENT_NAME', 'workflow_dispatch')
    monkeypatch.setenv('GH_TOKEN', 'fixture')

    def endpoint(url, _):
        if '/runs?' in url:
            return dict(workflow_runs=runs)
        return dict(artifacts=[dict(name='d1-before-2026-12-18', expired=False,
                                    workflow_run=dict(id=r['id'], head_branch='master')) for r in runs])

    monkeypatch.setattr(audit, 'request', endpoint)
    audit.prepare(BEFORE.replace(hour=12), audit.BEFORE)
    assert not output.exists()
    audit.prepare(BEFORE, audit.BEFORE)
    assert output.read_text().splitlines() == ['phase=before', 'target=2026-12-18']
    with pytest.raises(ValueError):
        audit.artifact_run('before', TARGET)
    runs.append(dict(failed, id=12, event='workflow_dispatch', display_title='D1 observation before'))
    with pytest.raises(ValueError):
        audit.artifact_run('before', TARGET, retry=True)
    runs[1]['conclusion'] = 'success'
    assert audit.artifact_run('before', TARGET, retry=True) == 12
    output.write_text('')
    audit.prepare(AFTER, audit.AFTER)
    assert output.read_text().splitlines() == ['phase=after', 'target=2026-12-18', 'prior=12']
    runs[0]['conclusion'] = 'success'
    with pytest.raises(ValueError):
        audit.artifact_run('before', TARGET)


def test_continuity_errors_are_actionable_without_discarding_baseline():
    db = SimpleNamespace(storage={'largestBytes': 192942080, 'allocatedBytes': 664236032},
                         calls=55, reads=4970, writes=0, query=None, read=None)

    def usage(_, day):
        return dict(day=day, status='available', continuityErrors=5, retentionErrors=0,
                    d1ReadWarning=False, d1WriteWarning=False, workerWarning=False, retentionRequests=741)

    def row(n):
        section = dict(eligible=n, protected=0, protectedHash='1'*64)
        return dict(status='sealed', ivRows=782, ivHash='2'*64, evidenceHash='3'*64, chains=section, books=section)

    evening = audit.observe(BEFORE, audit.BEFORE, db, lambda *a: row(2), usage)
    assert not evening['alerts'] and '5 errors' in evening['warnings'][0]
    morning = audit.observe(AFTER, audit.AFTER, db, lambda *a: row(0), usage, evening['indices'])
    assert morning['evidence'] == 'review_required' and '5 errors on 2026-12-23' in morning['alerts'][0]
    assert morning['removed'] == dict.fromkeys(audit.SYMBOLS, 4)


def test_failed_morning_report_stays_visible_without_empty_retry(monkeypatch):
    calls = []
    monkeypatch.setattr('subprocess.run', lambda *a, **kw: calls.append(a))
    failed = dict(id=9, path=audit.FLOW, head_repository=dict(full_name=audit.REPO),
                  head_branch='master', event='schedule', status='completed', run_attempt=1,
                  created_at=AFTER.isoformat(), conclusion='failure')
    artifacts = [dict(name='d1-after-2026-12-18', workflow_run=dict(id=9), expired=False)]

    def send(url, _):
        return dict(workflow_runs=[failed]) if '/runs?' in url else dict(artifacts=artifacts)

    audit.catchup(AFTER, 'fixture', send)
    assert not calls
    artifacts.clear()
    audit.catchup(AFTER, 'fixture', send)
    assert len(calls) == 1


def test_snapshot_credit_needs_same_full_day_and_reconciled_report(monkeypatch):
    day = BEFORE.date()
    since = BEFORE.replace(hour=16, minute=17)
    r = dict(event='workflow_dispatch', id=11, status='completed', conclusion='success',
             created_at=since.isoformat(), updated_at=since.isoformat())
    name = 'Reconcile owner alert for missing data, collector outages or storage'
    step = dict(name=name, conclusion='success')
    monkeypatch.setattr(ops.watch, 'api', lambda url: dict(jobs=[dict(steps=[step])]))

    def due(title, **changes):
        return ops.due([dict(r, display_title=title, **changes)], BEFORE, since, ops.HOUR,
                       verified=lambda run: ops.full_snapshot(run, day))

    assert not due('Full snapshot', event='schedule')
    assert not due('Full snapshot 2026-12-23')
    assert due('Full snapshot 2026-12-22') and due('Partial snapshot')
    assert not due('Partial snapshot', status='queued')
    assert not due('Partial snapshot', updated_at=BEFORE.isoformat())
    step['conclusion'] = 'skipped'
    assert due('Full snapshot', event='schedule')
    assert not ops.snapshot_budget([r, dict(r, id=12)], since)
    workflow = (Path(__file__).parents[2]/'.github/workflows/snapshot-recovery.yml').read_text()
    assert name in workflow and "!inputs.through" in workflow
    assert "env.RECOVERY_DAY != ''" in workflow and 'REQUESTED_RECOVERY_DAY:' in workflow


@pytest.mark.parametrize("fault,retry,warn", [
    ("missing", True, False), ("skipped", True, False), ("failure", False, True),
    ("queued", False, False), ("in_progress", False, False), ("success", False, False),
    ("partial", True, False), ("skipped_report", True, False), ("spent", False, False),
])
def test_late_eod_requires_its_own_full_pass_under_one_budget(fault, retry, warn, monkeypatch):
    day = date(2026, 12, 28)
    first = datetime(2026, 12, 28, 16, 17, tzinfo=audit.IST)
    late = first.replace(hour=22, minute=37)
    step = {"name": "Reconcile owner alert for missing data, collector outages or storage",
            "conclusion": "skipped" if fault == "skipped_report" else "success"}
    monkeypatch.setattr(ops.watch, "api", lambda u: dict(jobs=[dict(steps=[step])]))
    early = dict(id=1, status="completed", conclusion="success", event="schedule",
                 display_title="Full snapshot", created_at=first.isoformat(), updated_at=first.isoformat())
    runs = [early]
    if fault == "spent":
        runs += [dict(early, id=i, event="workflow_dispatch") for i in (2, 3)]
    elif fault != "missing":
        later = dict(early, id=2, created_at=late.isoformat(), updated_at=late.isoformat())
        if fault in ("queued", "in_progress"):
            later.update(status=fault, conclusion=None)
        elif fault == "partial":
            later.update(display_title="Partial snapshot")
        elif fault in ("failure", "skipped"):
            later.update(conclusion=fault)
        runs.insert(0, later)
    assert ops.snapshot_window(late, day, first, runs)[0] == first
    now = late + (2*ops.HOUR if fault in ("partial","skipped_report") else 30*ops.MINUTE)
    since, eligible, warnings = ops.snapshot_window(now, day, first, runs)
    assert since == late and bool(warnings) == warn
    permitted = ops.snapshot_budget(runs, first) and ops.due(
        eligible, now, since, ops.HOUR, verified=lambda r: ops.full_snapshot(r, day))
    assert permitted == retry
    assert ops.snapshot_window(now, day, now, runs)[0] == now


def test_explicit_recheck_keeps_other_days_and_unscoped_alerts(tmp_path, monkeypatch):
    report = tmp_path/'report.json'
    report.write_text('[]')
    monkeypatch.setenv('GITHUB_REPOSITORY', 'owner/repo')
    monkeypatch.setenv('CHECK_OUTCOME', 'success')
    monkeypatch.setenv('RECOVERY_DAY', '2026-12-18')
    monkeypatch.setenv('REQUESTED_RECOVERY_DAY', '2026-12-18')
    prior = dict(number=8, assignees=[dict(login='owner')], state='open',
                 body='<!-- volatility-lab-eod-recovery -->\n- 2026-12-18 A\n- 2026-12-23 B\n- Storage warning')

    def api(method, path, data=None, **kw):
        if method == 'GET':
            return [[prior]]
        assert method == 'PATCH'
        prior['body'] = data['body']
        return prior

    args = ['--recovery', '--report', str(report)]
    assert issue.main(args, api=api) == 0
    assert '2026-12-18' not in prior['body']
    assert '2026-12-23 B' in prior['body'] and 'Storage warning' in prior['body']
    monkeypatch.setenv('REQUESTED_RECOVERY_DAY', '2026-12-23')
    assert issue.main(args, api=api) == 1 and '2026-12-23 B' in prior['body']
