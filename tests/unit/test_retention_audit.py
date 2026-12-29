from copy import deepcopy
from datetime import date, datetime
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import retention_audit as audit, retention_client as client

TARGET = date(2026, 12, 17)
BEFORE = datetime(2026, 12, 22, 22, 19, tzinfo=audit.IST)
AFTER = datetime(2026, 12, 23, 6, 13, tzinfo=audit.IST)


def sealed(n=3):
    return dict(status='sealed', ivRows=782, ivHash='b'*64, evidenceHash='a'*64,
                chains=dict(eligible=n, protected=2, protectedHash='c'*64),
                books=dict(eligible=n, protected=4, protectedHash='e'*64))


@pytest.mark.parametrize('hm,phase', [('2219', 'before'), ('0005', 'before'), ('0613', 'after')])
def test_observation_day(hm, phase):
    t = (BEFORE if hm == '2219' else AFTER).replace(hour=int(hm[:2]), minute=int(hm[2:]))
    assert audit.plan(t, audit.BEFORE if phase == 'before' else audit.AFTER) == (phase, TARGET)


def test_require_closed_utc_day_and_accept_late_evening_baseline():
    with pytest.raises(ValueError):
        audit.plan(AFTER.replace(hour=5, minute=29), audit.AFTER)
    assert audit.plan(AFTER.replace(hour=5, minute=30), audit.AFTER) == ('after', TARGET)
    row = dict(head_repository=dict(full_name=audit.REPO), event='schedule', path=audit.FLOW, id=77,
               created_at='2026-12-22T18:54:59Z', run_attempt=1, head_branch='master', conclusion='success')
    assert audit.earlier([row], TARGET) == 77
    with pytest.raises(ValueError):
        audit.earlier([dict(row, created_at='2026-12-22T18:55:00Z')], TARGET)


@pytest.mark.parametrize('hour,minute,cron', [(0, 25, audit.BEFORE), (4, 29, audit.AFTER), (8, 25, audit.AFTER),
                                            (10, 0, 'manual'), (23, 45, audit.AFTER), (12, 0, 'invalid')])
def test_reject_delayed_or_market_run(hour, minute, cron):
    with pytest.raises(ValueError):
        audit.plan(AFTER.replace(hour=hour, minute=minute), cron)


def test_baseline_origin_and_integrity(tmp_path):
    row = dict(head_repository=dict(full_name=audit.REPO), event='schedule', path=audit.FLOW, id=77,
               created_at='2026-12-22T16:49:27Z', run_attempt=1, head_branch='master', conclusion='success')
    impostors = [dict(row, **fields) for fields in (dict(run_attempt=2), dict(head_branch='other'),
                 dict(head_repository=dict(full_name='another/repo')), dict(path='other'), dict(conclusion='failure'),
                 dict(event='workflow_dispatch'), dict(created_at='2026-12-22T00:43:00Z'))]
    assert audit.earlier([row, *impostors], TARGET) == 77
    for subset in (impostors, [row, row]):
        with pytest.raises(ValueError):
            audit.earlier(subset, TARGET)
    p = tmp_path/'report.json'
    doc = dict(phase='before', schema=1, target=TARGET.isoformat(), run=77,
               started=BEFORE.isoformat(), finished=BEFORE.isoformat(), indices={s:sealed() for s in audit.SYMBOLS})
    p.write_text(json.dumps(doc))
    assert audit.predecessor(p, TARGET, 77) == doc
    for changes in (dict(schema=2), dict(run=79), dict(target='2026-12-18'), dict(phase='inventory'),
                    dict(finished=AFTER.isoformat()), dict(indices={}), dict(alerts=['incomplete']),
                    dict(started='2026-12-22T16:51:00+00:00', finished='2026-12-22T22:20:00+05:30')):
        p.write_text(json.dumps(dict(doc, **changes)))
        with pytest.raises(ValueError):
            audit.predecessor(p, TARGET, 77)


def test_do_not_credit_an_empty_baseline_or_incomplete_guard():
    assert audit.compare(sealed(), sealed(0)) == ('removed', 6)
    assert audit.compare(sealed(0), sealed(0)) == ('already_empty', 0)
    no = dict(status='no_session')
    assert audit.compare(no, no) == ('no_session', 0)
    for row in (sealed(1), no, dict(sealed(0), ivHash='d'*64), dict(sealed(0), evidenceHash='f'*64),
                dict(sealed(0), ivRows=780), dict(sealed(0), payload=123)):
        with pytest.raises(ValueError):
            audit.compare(sealed(), row)
    for field in ('chains','books'):
        for key, value in (('protected',0), ('protectedHash','f'*64), ('eligible',False), ('eligible',-1)):
            row = sealed(0)
            row[field][key] = value
            with pytest.raises(ValueError):
                audit.compare(sealed(), row)


def test_prior_day_usage_does_not_break_a_complete_evening_baseline(tmp_path):
    db = SimpleNamespace(storage={'largestBytes':196026368, 'allocatedBytes':659996672},
                         calls=55, reads=25601, writes=0, read=None, query=None)
    def usage(q, day):
        return dict(day=day, status='available', d1ReadWarning=True, retentionErrors=0)
    report = audit.observe(BEFORE, audit.BEFORE, db, lambda *args: sealed(), usage)
    assert report['alerts'] == [] and '2026-12-21' in report['warnings'][0]
    path = tmp_path/'report.json'
    path.write_text(json.dumps(dict(report, run=77, finished=BEFORE.isoformat())))
    base = audit.predecessor(path, TARGET, 77)
    morning = audit.observe(AFTER, audit.AFTER, db, lambda *args: sealed(0), usage, base['indices'])
    assert morning['alerts'] and morning['evidence'] == 'review_required'
    assert morning['removed'] == dict.fromkeys(audit.SYMBOLS, 6)
    db.storage['largestBytes'] = 400_000_000
    unsafe = audit.observe(BEFORE, audit.BEFORE, db, lambda *args: sealed(), usage)
    assert unsafe['alerts'] and unsafe['warnings']


def test_manual_inventory_separates_only_verified_cross_day_continuity_errors():
    # A 24 Dec evening inventory reads 22 Dec keys. The last complete
    # provider day is 23 Dec UTC, which covers a different cleanup window.
    now = datetime(2026, 12, 24, 18, 32, tzinfo=audit.IST)
    db = SimpleNamespace(storage={'largestBytes': 196026368, 'allocatedBytes': 659996672},
                         calls=55, reads=25661, writes=0, read=None, query=None)

    def observe(at=now, snap=lambda *args: sealed(), **overrides):
        def usage(q, day):
            metrics = dict(day=day, status='available', continuityErrors=5, retentionErrors=0,
                           retentionRequests=741, d1ReadWarning=False, d1WriteWarning=False, workerWarning=False)
            return {**metrics, **overrides}
        return audit.observe(at, 'manual', db, snap, usage)

    report = observe()
    assert report['target'] == '2026-12-22'
    assert report['outcomes'] == dict.fromkeys(audit.SYMBOLS, 'inventory')
    assert report['alerts'] == [] and len(report['warnings']) == 1
    assert '5 errors on 2026-12-23 UTC' in report['warnings'][0]
    assert '2026-12-22' in report['warnings'][0]
    assert report['usage']['continuityErrors'] == 5
    assert report['evidence'] == 'observation_only' and not report['removed']
    assert not observe(continuityErrors=0)['warnings']
    # At 05:29 IST the prior UTC day still coincides with the target.
    assert observe(at=now.replace(hour=5, minute=29))['alerts']
    assert not observe(at=now.replace(hour=5, minute=30))['alerts']
    for change in (dict(day='2026-12-21'), dict(status='partial'), dict(retentionErrors=1),
                   dict(d1ReadWarning=True), dict(d1WriteWarning=True), dict(workerWarning=True)):
        assert observe(**change)['alerts']
    assert observe(snap=lambda *args: dict(status='no_session'))['alerts']
    broken = observe(snap=lambda _, s, d: {} if s == 'NIFTY' else sealed())
    assert broken['alerts'] and broken['outcomes']['NIFTY'] == 'unverified'
    db.storage['largestBytes'] = 400_000_000
    assert observe()['alerts']


def test_realistic_pair_and_denied_metrics():
    db = SimpleNamespace(storage={'largestBytes':204439552,'allocatedBytes':648404992},
                         calls=22, reads=13668, writes=0, read=None, query=None)
    snap = lambda *args: sealed(0)
    stats = lambda q, day: dict(day=day, status='unavailable')
    baseline = {s:sealed() for s in audit.SYMBOLS}
    result = audit.observe(AFTER, audit.AFTER, db, snap, stats, baseline)
    assert result['removed'] == {s:6 for s in audit.SYMBOLS}
    assert result['usage'] == {'day':'2026-12-22','status':'unavailable'} and result['alerts'] == []
    assert result['evidence'] == 'usage_unverified'
    metrics = dict(day='2026-12-22', status='available', retentionRequests=240, retentionErrors=0,
                   d1RowsWritten=29855, workerRequests=40000, d1RowsRead=100000,
                   continuityRequests=600, retentionCpuP99Us=5000, continuityCpuP99Us=4000,
                   cleanup=dict(open='2026-12-22T19:00:00Z',close='2026-12-22T23:00:00Z',
                                workerRequests=400, continuityRequests=300, retentionRequests=3,
                                continuityErrors=0, retentionErrors=0, continuityCpuP99Us=7000, retentionCpuP99Us=6000),
                   d1ReadWarning=False, d1WriteWarning=False, workerWarning=False, continuityErrors=0)
    full = dict(result, usage=metrics, baselineReads=13668)
    assert audit.evidence(full) == 'removal_and_usage_verified'
    hot = dict(metrics, retentionCpuP99Us=10_000, continuityCpuP99Us=9999,
               cleanup=dict(metrics['cleanup'], continuityCpuP99Us=13_820))
    assert audit.evidence(dict(full, usage=hot)) == 'execution_unverified'
    warnings = audit.observe(AFTER, audit.AFTER, db, snap, lambda q, day: hot, baseline)['warnings']
    assert len(warnings) == 2
    assert 'full day · retention CPU p99 10.000 ms' in warnings[0]
    assert 'cleanup · continuity CPU p99 13.820 ms' in warnings[1]
    # A missing provider counter cannot erase a separately measured CPU overrun.
    assert audit.cpu_warnings(dict(hot, status='partial', d1RowsRead=None), hot['day']) == warnings
    assert audit.cpu_warnings(hot, '2026-12-23') == []
    assert not audit.cpu_warnings(metrics, metrics['day'])
    impossible = dict(full, removed=dict(result['removed'], NIFTY=20699),
                      usage=dict(metrics, retentionRequests=1))
    assert audit.evidence(impossible) == 'execution_unverified'
    assert audit.evidence(dict(full, usage=dict(metrics, d1RowsWritten=29))) == 'usage_unverified'
    assert audit.evidence(dict(full, usage=dict(metrics, retentionRequests=2))) == 'execution_unverified'
    assert audit.evidence(dict(full, usage=dict(metrics, retentionRequests=3))) == 'removal_and_usage_verified'
    for changes in (dict(day='2026-12-21'), dict(status='partial'), dict(retentionRequests=0),
                    dict(retentionErrors=1), dict(d1WriteWarning=True), dict(continuityErrors=1)):
        assert audit.evidence(dict(full, usage=dict(metrics, **changes))) != 'removal_and_usage_verified'
    assert audit.evidence(dict(full, outcomes=dict.fromkeys(audit.SYMBOLS, 'already_empty'))) == 'no_removal_observed'
    assert audit.evidence(dict(full, outcomes=dict.fromkeys(audit.SYMBOLS, 'no_evidence'))) == 'incomplete_comparison'
    missing = audit.observe(AFTER, audit.AFTER, db, snap, stats)
    assert missing['alerts'] and missing['removed'] == {} and missing['usage'] == result['usage']
    def damaged(read, symbol, day):
        if symbol == 'SENSEX':
            raise ValueError('private diagnostic')
        return sealed(0)
    result = audit.observe(AFTER, audit.AFTER, db, damaged, stats, baseline)
    assert result['alerts'] and 'private' not in json.dumps(result)
    assert result['outcomes'] == {s:'unverified' if s=='SENSEX' else 'removed' for s in audit.SYMBOLS}
    db.storage['largestBytes'] = 400_000_000
    assert audit.observe(BEFORE, audit.BEFORE, db, snap, stats)['alerts']


def test_no_session_or_pre_export_is_not_deletion():
    db = SimpleNamespace(storage={'largestBytes':204439552,'allocatedBytes':648404992},
                         calls=0, reads=0, writes=0, read=None, query=None)
    stats = lambda q, day: {'status':'partial', 'day':day, 'workerWarning':True}
    baseline = {s:dict(status='no_session') for s in audit.SYMBOLS}
    now = AFTER.replace(day=21)
    result = audit.observe(now, audit.AFTER, db, None, stats)
    assert result['alerts'] and set(result['outcomes'].values()) == {'before_exports'}
    result = audit.observe(AFTER, audit.AFTER, db, lambda *a:dict(status='no_session'), stats, baseline)
    assert result['removed'] == {} and set(result['outcomes'].values()) == {'no_evidence'}


def test_reader_only_sends_bounded_selects(monkeypatch):
    monkeypatch.setenv('VL_D1_ACCOUNT_ID', 'a'*32)
    monkeypatch.setenv('VL_D1_READ_TOKEN', 'dummy')
    requests = []
    cfg = client.tomllib.loads((client.ROOT/'operations/iv-backup/wrangler.toml').read_text())
    rec = dict(success=True, meta=dict(rows_written=0, rows_read=30, changed_db=False), results=[])
    def request(url, token, payload=None):
        if payload is None:
            return dict(success=True, result=[dict(name=x['database_name'],uuid=f'{i:036}',file_size=1024)
                                               for i,x in enumerate(cfg['d1_databases'])])
        requests.append(payload)
        return dict(success=True, result=[deepcopy(rec)])
    monkeypatch.setattr(client, 'request', request)
    db = client.Reader()
    assert db.storage['allocatedBytes'] == 10*1024
    for binding, sql in [('NIFTY','DELETE FROM iv'), ('other','SELECT 1'), ('SENSEX','SELECT 1; UPDATE iv')]:
        with pytest.raises(ValueError):
            db.read(binding, sql)
    assert requests == []
    db.read('NIFTY','SELECT 1')
    assert (db.reads,db.writes,db.calls)==(30,0,1)
    rec['meta']['rows_written']=1
    with pytest.raises(ValueError):
        db.read('NIFTY','SELECT 1')
    db.calls = 80
    with pytest.raises(ValueError):
        db.read('NIFTY','SELECT 1')
    assert len(requests)==2
    with pytest.raises(ValueError):
        db.query('mutation Test {}',{})
    with pytest.raises(ValueError):
        client.RejectRedirect().redirect_request(None)


def test_public_observer_has_no_mutating_grants():
    yml = (Path(__file__).parents[2]/audit.FLOW).read_text()
    assert yml.count('cron:') == 2 and audit.BEFORE in yml and audit.AFTER in yml
    assert 'write' not in yml and 'master' in yml and 'actions: read' in yml
    assert 'retention-days: 30' in yml and 'digest-mismatch: error' in yml
    assert yml.count('secrets.') == 2 and 'VL_D1_READ_TOKEN' in yml and 'VL_D1_ACCOUNT_ID' in yml
    assert 'scripts/retention_*.py' in yml
    assert "options: ['inventory', 'before', 'after']" in yml
    assert 'inputs.' not in yml.replace('inputs.window', '')
    assert 'inputs.' not in yml.split('steps:', 1)[1]
    assert yml.index('scripts.d1_budget reserve') < yml.index('scripts.retention_audit measure')


def test_missed_window_records_no_evidence(tmp_path, monkeypatch):
    summary = tmp_path/'report'
    monkeypatch.setenv('GITHUB_STEP_SUMMARY', str(summary))
    audit.prepare(BEFORE.replace(hour=13), audit.BEFORE)
    assert 'No D1 query issued. No new retention evidence' in summary.read_text(encoding='utf8')


def test_no_session_separates_execution_errors_and_keeps_gate_closed():
    report = dict(phase='after', outcomes=dict.fromkeys(audit.SYMBOLS, 'no_evidence'),
                  usage=dict(retentionErrors=0, continuityErrors=17), alerts=['continuity'])
    message = audit.assessment(report)
    assert 'no removal proved' in message
    assert 'Retention Worker errors · 0' in message and 'Continuity Worker errors · 17' in message
    assert audit.evidence(report) == 'review_required'
    report['usage'].clear()
    assert audit.assessment(report).count('unknown') == 2


def test_partial_provider_evidence_and_held_block_keep_distinct_findings():
    db = SimpleNamespace(storage={'largestBytes':204439552, 'allocatedBytes':648404992},
                         calls=22, reads=13668, writes=0, read=None, query=None)
    base = {s:sealed(80) for s in audit.SYMBOLS}
    left = sealed(0)
    left['chains']['eligible'], left['books']['eligible'] = 32, 36
    def usage(q, day):
        return dict(day=day, status='partial', continuityErrors=6, retentionErrors=None,
                    cleanup=dict(open=day+'T19:00:00Z', close=day+'T23:00:00Z',
                                 retentionErrors=1, continuityErrors=0, retentionCpuP99Us=15841))
    def observe():
        return audit.observe(AFTER, audit.AFTER, db,
                             lambda _,s,d:left if s == 'SENSEX' else sealed(0), usage, base)
    report = observe()
    assert 'SENSEX 68 eligible rows remain (32 chains, 36 books)' in report['alerts'][0]
    assert 'SENSEX' not in report['removed'] and report['evidence'] == 'review_required'
    assert any('cleanup error count 1' in line for line in report['alerts'])
    assert '15.841 ms' in report['warnings'][0]
    assert 'retention 1, continuity 0' in audit.assessment(report)
    left['books']['protectedHash'] = 'f'*64
    changed = observe()
    assert 'changed evidence' in changed['alerts'][0] and 'match the baseline' not in changed['alerts'][0]
