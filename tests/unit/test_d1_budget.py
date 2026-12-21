from datetime import UTC, date, datetime
import subprocess

import pytest
from scripts import continuity, d1_budget as monitor, retention_audit as audit


@pytest.mark.parametrize("level", [50, 70, 85, 100])
def test_thresholds(level):
    for name, limit in monitor.LIMITS.items():
        values = dict(reads=0, writes=0)
        values[name] = limit * level // 100 - 1
        assert monitor.levels(values)[name] < level
        values[name] += 1
        assert monitor.levels(values)[name] == level


def test_account_only_analytics(monkeypatch):
    monkeypatch.setenv("VL_D1_READ_TOKEN", "fixture")
    monkeypatch.setenv("VL_D1_ACCOUNT_ID", "a"*32)
    now = datetime(2026, 12, 21, 11, 6, tzinfo=audit.IST)
    data = {"dimensions": {"date": "2026-12-21"}, "sum": {"rowsRead": 7559487, "rowsWritten": 26814}}
    def send(url, token, payload):
        assert url == "https://api.cloudflare.com/client/v4/graphql"
        assert payload["query"].lstrip().startswith("query")
        assert payload["variables"]["start"] == "2026-12-21T00:00:00Z"
        assert payload["variables"]["end"] == "2026-12-21T05:36:00Z"
        return {"data": {"viewer": {"accounts": [{"d1AnalyticsAdaptiveGroups": [data]}]}}}
    assert monitor.measure(now, send) == dict(reads=7559487, writes=26814)
    with pytest.raises(ValueError):
        monitor.measure(datetime(2026, 12, 22, 0, 0, tzinfo=UTC), send)
    data["dimensions"]["date"] = "2026-12-20"
    with pytest.raises(ValueError):
        monitor.measure(now, send)
    with pytest.raises(ValueError):
        monitor.measure(now, lambda *a: {"errors": [{"message": "secret"}]})


def test_one_incident_with_escalation_and_verified_reset():
    calls, issues = [], []
    def api(method, path, data=None, **kwargs):
        if method == 'GET':
            return [issues]
        calls.append((method, path, data))
        if method == 'POST' and not path.endswith('/comments'):
            issues.append(dict(data, number=1))
        if method == 'PATCH':
            issues[0].update(data)
    for n in [49,50,50,70,85,85,100]:
        monitor.reconcile(api,"2026-12-21",dict(reads=50000*n,writes=230))
    assert sum(path.endswith('/comments') for _,path,_ in calls)==3
    assert len(issues)==1
    monitor.reconcile(api, "2026-12-22", None)
    assert '100%' in issues[0]['body'] and 'unavailable' in issues[0]['body']
    monitor.reconcile(api,"2026-12-22",dict(reads=5,writes=9))
    assert issues[0]['state']=='closed'


def test_prior_day_recovery_waits_until_after_reset():
    def check(t):
        now=datetime.fromisoformat(t).replace(tzinfo=audit.IST)
        return continuity.snapshot_cutoff(now, {"NFO":[(now,now)]})
    assert check('2026-12-21T23:59') is None
    assert check('2026-12-22T06:24') is None
    assert check('2026-12-22T06:25') == datetime(2026,12,22,6,25,tzinfo=audit.IST)
    assert check('2026-12-22T08:00') is None


@pytest.mark.parametrize('when,phase', [('2026-12-22T22:45','before'),('2026-12-23T07:45','after')])
def test_single_missed_retention_dispatch(monkeypatch,when,phase):
    calls=[]
    monkeypatch.setattr(subprocess,'run',lambda args, **kwargs:calls.append(args))
    now=datetime.fromisoformat(when).replace(tzinfo=audit.IST)
    jobs=[]
    def send(*args):
        return {'workflow_runs':jobs}
    audit.catchup(now,'test',send)
    assert calls[0][-1]=='window='+phase
    job=dict(path=audit.FLOW,head_repository=dict(full_name=audit.REPO),head_branch="master",
             run_attempt=1,status='completed',conclusion='success',event='workflow_dispatch',id=77,
             display_title='D1 observation '+phase,created_at=now.isoformat())
    jobs.append(job)
    audit.catchup(now,'test',send)
    audit.catchup(now.replace(hour=12),'test',send)
    assert len(calls)==1
    if phase=='before':
        assert audit.earlier(jobs,date(2026,12,17))==77
