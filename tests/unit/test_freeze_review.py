"""A dated decision needs a real cleanup and complete session, even for green jobs."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace

import pytest

from scripts import freeze_review as f, retention_proof as proof, retention_usage


def clock(s):
    return datetime.fromisoformat("2026-12-"+s+"+05:30")


def cleanup():
    before = dict(schema=1, phase="before", run=101, target=str(f.TARGET),
                  started=clock("26T22:19").isoformat(), finished=clock("26T22:20").isoformat(),
                  alerts=[], indices={}, protectedContent="row-sha256-v1",
                  probe=dict(rowsRead=18000, rowsWritten=0, queries=45),
                  storage=dict(allocatedBytes=1_000_000_000, largestBytes=205_000_000))
    for name, (total, keep, iv) in f.EXPECTED.items():
        cell = dict(eligible=0, protected=keep, protectedHash="0"*64)
        before["indices"][name] = dict(status="sealed", ivRows=iv, ivHash="1"*64, evidenceHash="2"*64,
                                       chains=cell, books=dict(cell, protected=0, eligible=total-keep))
    after = deepcopy(before)
    after.update(phase="after", run=102, baselineRun=101, baselineReads=18000, started=clock("27T06:14").isoformat(),
                 finished=clock("27T06:15").isoformat(), removed={}, outcomes={},
                 evidence="removal_and_usage_verified",
                 usage=dict(day="2026-12-26", status="available", d1RowsRead=420000, d1RowsWritten=33000,
                            workerRequests=45000, retentionRequests=240, retentionErrors=0,
                            retentionCpuP99Us=8000, continuityErrors=0, continuityRequests=5000, continuityCpuP99Us=5000,
                            cleanup=dict(open="2026-12-26T19:00:00Z", close="2026-12-26T23:00:00Z",
                                         workerRequests=650, retentionRequests=240, retentionErrors=0,
                                         retentionCpuP99Us=8000, continuityErrors=0, continuityRequests=400,
                                         continuityCpuP99Us=5000),
                            d1ReadWarning=False, d1WriteWarning=False, workerWarning=False))
    for name, row in after["indices"].items():
        after["removed"][name] = row["books"]["eligible"]
        row["books"]["eligible"] = 0
        after["outcomes"][name] = "removed"
    return before, after


def test_sql_projects_only_protected_data_and_uses_primary_key():
    db = sqlite3.connect(":memory:")
    try:
        db.execute("CREATE TABLE chains (minute INTEGER,expiry TEXT,symbol TEXT,requested_ms INTEGER,"
                   "received_ms INTEGER,payload BLOB,PRIMARY KEY(minute,expiry)) WITHOUT ROWID")
        db.executemany("INSERT INTO chains VALUES(?,?,'SENSEX',1,2,X'ABCD')",
                       [(1, "a"), (2, "a"), (3, "a"), (3, "b")])
        sql = ("SELECT minute,expiry,symbol"+proof._protected_columns("expiry", {1,3}, 3)
               +" FROM chains WHERE minute>=? AND minute<? ORDER BY minute,expiry LIMIT 4801")
        args = ("a", 1, 4)
        assert "SEARCH chains USING PRIMARY KEY" in db.execute("EXPLAIN QUERY PLAN "+sql, args).fetchone()[3]
        result = db.execute(sql,args).fetchall()
        assert [r[-1] for r in result] == [None, "ABCD", "ABCD", None]
        db.execute("UPDATE chains SET payload=X'ABCE' WHERE minute=2")
        assert proof._hash(result) != proof._hash(db.execute(sql,args).fetchall())
        with pytest.raises(ValueError):
            proof._protected_columns("expiry", {"1)"}, 3)
    finally:
        db.close()


def test_valid_proof():
    assert "10,609 eligible" in f.storage_check(*cleanup())


@pytest.mark.parametrize("scope,field,bad", [
    ("day","d1RowsRead",1), ("day","d1RowsRead",18000), ("day","d1RowsWritten",10609),
    ("day","d1RowsWritten",10803), ("day","workerRequests",5000), ("day","continuityCpuP99Us",50000),
    ("day","retentionCpuP99Us",float("nan")), ("day","continuityRequests",True),
    ("cleanup","workerRequests",639), ("cleanup","continuityErrors",1), ("cleanup","retentionErrors",False),
    ("cleanup","open","2026-12-25T19:00:00Z"), ("cleanup","retentionRequests",116),
    ("cleanup","continuityRequests",193), ("cleanup","retentionRequests",241),
    ("cleanup","continuityCpuP99Us",10000), ("cleanup","retentionCpuP99Us",None)])
def test_cost_must_agree_with_comparison_and_cleanup_interval(scope, field, bad):
    before, after = cleanup()
    usage = after["usage"]
    (usage if scope=="day" else usage["cleanup"])[field] = bad
    assert f.audit.evidence(after) != "removal_and_usage_verified"
    assert "removal observed" in f.audit.assessment(after)
    with pytest.raises(ValueError):
        f.storage_check(before, after)


def test_usage_is_bound_to_actual_evening_read_probe():
    before, after = cleanup()
    after["baselineReads"] -= 1
    with pytest.raises(ValueError):
        f.storage_check(before, after)


@pytest.mark.parametrize("case", ["clean","one_read","deletes_only","missing","slow","window_errors"])
def test_real_usage_to_owner_review_witnesses_cleanup_separately(monkeypatch, tmp_path, case):
    before, after = cleanup()
    day = "2026-12-26"
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock("27T06:14").astimezone(tz)
    monkeypatch.setattr(retention_usage, "datetime", Clock)
    before_path = tmp_path / "report.json"
    before_path.write_text(json.dumps(before))
    base = f.audit.predecessor(before_path, f.TARGET, 101)
    calls = []
    def worker(name, requests, cpu, errors=0):
        return dict(dimensions=dict(date=day,scriptName="vl-"+name),sum=dict(requests=requests,errors=errors),
                    quantiles=dict(cpuTimeP99=cpu))
    def query(doc, params):
        calls.append(params)
        if "d1AnalyticsAdaptiveGroups" in doc:
            metrics = dict(rowsRead=1 if case=="one_read" else 28609,
                           rowsWritten=10609 if case=="deletes_only" else 11290)
            data = dict(d1AnalyticsAdaptiveGroups=[dict(dimensions=dict(date=day), sum=metrics)])
        else:
            daily = [worker("eod-retention",240,8000),worker("d1-continuity",5000,5000)]
            data = dict(workersInvocationsAdaptive=daily)
            if case!="missing":
                data["cleanup"] = [daily[0],worker("d1-continuity",400,50000 if case=="slow" else 6000,
                                                  int(case=="window_errors"))]
        return dict(data=dict(viewer=dict(accounts=[data])))
    db = SimpleNamespace(storage=after["storage"], reads=18000, calls=45, writes=0, query=query, read=None)
    report = f.audit.observe(clock("27T06:14"), f.audit.AFTER, db, lambda _,s,d: after["indices"][s],
                             retention_usage.usage,base["indices"],baseline_reads=base["probe"]["rowsRead"])
    report.update({k:after[k] for k in ("finished","protectedContent","run","baselineRun")})
    assert len(calls)==2 and report["removed"]==after["removed"]
    assert "removal observed" in f.audit.assessment(report)
    monkeypatch.setattr(f,"observation",lambda phase:before if phase=="before" else report)
    title, notes, blockers = f.review("cleanup",clock("27T09:00"),tmp_path,[])
    assert (title=="Cleanup verified" and not blockers)==(case=="clean")


@pytest.mark.parametrize("field", ["date", "iv", "protected", "count", "cost", "cpu", "pending", "proof",
                                   "read", "retention", "prior", "before", "alert", "continuity", "wrong_day"])
def test_unsafe_cleanup_fails(field):
    a,b=cleanup()
    index=b["indices"]["NIFTY"]
    if field=="date": b["target"]="2026-12-20"
    if field=="iv": index["ivHash"]="4"*64
    if field=="protected": index["chains"]["protectedHash"]="3"*64
    if field=="count":
        index["chains"]["protected"]-=1
        a["indices"]["NIFTY"]["chains"]["protected"]-=1
    if field=="cost": b["usage"]["d1RowsWritten"]=0
    if field=="cpu": b["usage"]["retentionCpuP99Us"]=10000
    if field=="pending": index["books"]["eligible"]=1
    if field=="proof": b["protectedContent"]="keys_only"
    if field=="read": b["probe"]["rowsWritten"]=1
    if field=="retention": b["usage"]["retentionErrors"]=1
    if field=="prior": b["baselineRun"]=999
    if field=="before": a["started"]=clock("26T15:00").isoformat()
    if field=="alert": b["alerts"]=["missing"]
    if field=="continuity": b["usage"]["continuityErrors"]=2
    if field=="wrong_day": b["usage"]["day"]="2026-12-27"
    with pytest.raises(ValueError):
        f.storage_check(a,b)


def session(monkeypatch, folder):
    monkeypatch.setenv("GITHUB_RUN_ID","999")
    monkeypatch.setenv("FREEZE_CHECKS","success-success-success-success-success-success")
    for name in ("capture-health","capture-health.pending","continuity"):
        (folder/(name+".json")).write_text("[]")
    now = clock("28T23:17")
    health = dict(runtime_used_ms=4_700_000, runtime_limit_minutes=85)
    day=dict(day=f.DAY)
    predictions={s:dict(training_through=f.DAY) for s in f.SYMBOLS}
    docs={"primary status":health, "secondary status":health, "primary latest":day, "secondary latest":day,
          "latest-snapshot.json":day, "secondary-latest-snapshot.json":day,
          "live_state.json":dict(forecasts=predictions),
          "index-research.json":dict(indices={s:dict(forecast=r) for s,r in predictions.items()}),
          "eod-chains.json":dict(indices=dict.fromkeys(f.SYMBOLS, day))}
    f.save_health(docs,now,dict.fromkeys(("NFO","BFO"),clock("28T15:45")),folder)
    data={}
    text="## "+f.DAY+" IST · closed session\n"
    for g,symbols in f.GROUPS.items():
        coverage={}
        for s in symbols:
            text+=f"{s} · 1024 D1 chains · 3 Google fallback · marks\n|{s}|391|0|0|0|5|391|2|0|391|\n"
            coverage[s]=dict(expectedMinutes=391,nativeMinutes=391,bookMinutes=391, nativeClose=True,
                             bookAtClose=True,candleOnlyMinutes=0,unresolvedMinutes=0,
                             missingNativeRanges=[],missingBookRanges=[],unresolvedRanges=[])
        data[g]={f.DAY:dict(digest="1"*64,files=391,coverageVersion=2,missing=[],pendingDailyClose=[],coverage=coverage)}
    return now, data, text


@pytest.mark.parametrize("case",["good","gap","wrong","receipt","cap","health","date","short","duplicate","alert"])
def test_session_is_strict(tmp_path,monkeypatch,case):
    now,data,text=session(monkeypatch,tmp_path)
    if case=="good":
        assert "1,955" in f.session_check(tmp_path,now,data,text)
        return
    if case=="gap":text=text.replace("|391|2|0|391|","|389|2|0|389|",1)
    if case=="wrong":text=text.replace("NIFTY ·","OLD ·")
    if case=="date":text=text.replace(f.DAY,"2026-12-24")
    if case=="receipt":data["primary"][f.DAY]["missing"].append("NIFTY")
    if case=="duplicate":text+=text
    if case=="alert":(tmp_path/"continuity.json").write_text('["unresolved"]')
    if case=="health":monkeypatch.setenv("FREEZE_CHECKS","failure-success-success-success-success-success")
    if case=="short":data["secondary"][f.DAY]["coverage"]["SENSEX"]["nativeMinutes"]=390
    if case=="cap":
        path=tmp_path/"freeze-health.json"
        report=json.loads(path.read_bytes())
        report["runtime"]["primary"]=4_800_000
        path.write_text(json.dumps(report))
    with pytest.raises(ValueError):
        f.session_check(tmp_path,now,data,text)


def test_unique_comments_and_review_window(tmp_path,monkeypatch):
    now,data,text=session(monkeypatch,tmp_path)
    monkeypatch.setattr(f, "publication", lambda instant: "Verified delivery")
    monkeypatch.setattr(f, "closing_record", lambda rid: (json.loads((tmp_path/"freeze-health.json").read_bytes()),
                                                          clock("28T23:40")))
    a,b=cleanup()
    monkeypatch.setattr(f,"observation",lambda phase:a if phase=="before" else b)
    monkeypatch.setattr(f,"latest_archive",lambda instant:499)
    monkeypatch.setattr(f,"latest_snapshot",lambda instant:(500,text))
    monkeypatch.setattr(f.watch,"receipt",lambda g:data[g])
    items,comments=[],[]
    def api(method,path,body=None,**kwargs):
        store=comments if "/comments" in path else items
        if method=="GET": return [store]
        store.append(dict(**body,number=77,user={"login":f.BOT},state="open"))
        return store[-1]
    for stamp in ("26T22:00","27T08:34","28T09:15","28T22:59","29T08:15","30T10:00"):
        assert f.window(clock(stamp)) is None
    for stamp in (clock("27T08:45"),clock("27T09:20"),now,clock("28T23:40"),clock("29T07:00")):
        if f.window(stamp) == "final":
            fresh_health(tmp_path, stamp)
        f.deliver(stamp,tmp_path,api)
    assert len(items)==1 and len(comments)==2
    assert "Cleanup verified" in comments[0]["body"]
    assert "Ready for a one-year" in comments[1]["body"]
    assert "Hold" in f.review("missed",clock("29T07:00"),tmp_path,[])[0]
    issue=dict(state="open",body=next(iter(f.INCIDENTS)),number=300)
    assert "Hold" in f.review("final",now,tmp_path,[issue])[0]


def fresh_health(folder, stamp):
    path = folder / "freeze-health.json"
    path.write_text(json.dumps(dict(json.loads(path.read_bytes()), at=stamp.isoformat())))


def test_freeze_workflow_waits_for_same_run_d1_and_fails_on_delivery_errors():
    workflow = (Path(__file__).parents[2]/".github/workflows/capture-health.yml").read_text()
    job = workflow.split("\n  inspect:\n", 1)[1]
    assert "needs: [archive-catchup, credential-check, d1-watch]" in job
    assert "!cancelled()" in job.split("permissions:")[0]
    step = job.split("- name: Review the two December",1)[1]
    assert "continue-on-error" not in step
    checks, = [s for s in step.splitlines() if "FREEZE_CHECKS:" in s]
    assert "needs.d1-watch.result" in checks and "job.status" in checks
    assert checks.count("${{") == 6


@pytest.mark.parametrize("d1,job", [("failure","success"),("cancelled","success"),("skipped","success"),
                                    ("success","failure"),("","success")])
def test_failed_or_missing_d1_and_issue_writes_prevent_approval(tmp_path, monkeypatch, d1, job):
    now, data, text = session(monkeypatch, tmp_path)
    monkeypatch.setenv("FREEZE_CHECKS", f"success-success-success-success-{d1}-{job}")
    with pytest.raises(ValueError):
        f.session_check(tmp_path, now, data, text)


@pytest.mark.parametrize("cause", ["d1", "late_snapshot", "morning", "missing_job", "lost_notice"])
def test_later_failure_revokes_ready_and_reopens_closed_review(tmp_path, monkeypatch, cause):
    now, data, text = session(monkeypatch, tmp_path)
    monkeypatch.setattr(f, "publication", lambda instant: "Verified delivery")
    before, after = cleanup()
    monkeypatch.setattr(f, "observation", lambda phase: before if phase=="before" else after)
    monkeypatch.setattr(f, "latest_archive", lambda instant: 50)
    monkeypatch.setattr(f, "latest_snapshot", lambda instant: (51, text))
    monkeypatch.setattr(f.watch, "receipt", data.__getitem__)
    bot = {"login": f.BOT}
    thread = dict(number=7, state="closed", user=bot, body=f.MARK)
    items, comments = [thread], []
    fail = False

    def api(method, path, body=None, **kwargs):
        nonlocal fail
        if method == "GET":
            return [comments if "/comments?" in path else items]
        if method == "PATCH":
            if path.endswith("/issues/7"):
                thread.update(body)
                return thread
            assert path.endswith("/issues/comments/91")
            comments[0].update(body)
            return comments[0]
        assert method == "POST" and path.endswith("/issues/7/comments") and thread["state"] == "open"
        if fail:
            fail = False
            raise TimeoutError()
        comments.append(dict(**body, id=91+len(comments), user=bot))
        return comments[-1]

    f.deliver(now, tmp_path, api)
    assert f.READY in comments[0]["body"]
    later = clock("29T06:37" if cause=="morning" else "28T23:37")
    if cause != "morning":
        fresh_health(tmp_path, later)
    if cause == "late_snapshot":
        monkeypatch.setattr(f, "latest_snapshot", lambda instant: None)
    elif cause == "missing_job":
        monkeypatch.delenv("FREEZE_CHECKS")
    else:
        items.append(dict(number=8, body="<!-- vl-d1-budget -->", user=bot, state="open"))
    if cause == "lost_notice":
        fail = True
        with pytest.raises(TimeoutError):
            f.deliver(later, tmp_path, api)
        items.pop()
    for stamp in (later, clock("29T07:00")):
        f.deliver(stamp, tmp_path, api)
    assert len(comments) == 2 and all(f.HOLD in c["body"] and f.READY not in c["body"] for c in comments)
    assert "@pankagsaini" in comments[-1]["body"]


def test_early_success_cannot_replace_late_recovery(monkeypatch):
    now = clock("28T23:32")
    run = dict(id=501, created_at=clock("28T16:47").isoformat(), display_title="Full snapshot",
               path=".github/workflows/snapshot-recovery.yml", head_branch="master", run_attempt=1,
               head_repository={"full_name": f.REPO}, event="schedule", conclusion="success")
    monkeypatch.setattr(f.watch, "runs", lambda flow: [run])
    with pytest.raises(ValueError):
        f.latest_snapshot(now)
    run.update(created_at=clock("28T22:45").isoformat(), conclusion="failure")
    with pytest.raises(ValueError):
        f.latest_snapshot(now)
    run.update(conclusion="success")
    jobs = [dict(name="recover", id=700, conclusion="success"),
            dict(name="notify", id=701, conclusion="success", steps=[dict(
                name="Reconcile owner alert for missing data, collector outages or storage", conclusion="success")])]
    monkeypatch.setattr(f.watch, "api", lambda path: {"jobs": jobs})
    monkeypatch.setattr(f, "job_log", lambda job: str(job))
    assert f.latest_snapshot(now) == (501, "700")
    jobs[1]["steps"][0]["conclusion"] = "skipped"
    with pytest.raises(ValueError):
        f.latest_snapshot(now)


def test_archive_requires_both_publication_steps(monkeypatch):
    run = dict(id=706, created_at=clock("28T21:48").isoformat(), path=".github/workflows/session-archive.yml",
               head_branch="master", run_attempt=1, head_repository={"full_name": f.REPO},
               event="schedule", conclusion="success")
    monkeypatch.setattr(f.watch, "runs", lambda flow: [run])
    jobs = [dict(name=name, conclusion="success", steps=[dict(name=step, conclusion="success")])
            for name, step in (("update","Validate the two public coverage receipts"),
                               ("publish","Commit validated data to its fixed publication branch"))]
    monkeypatch.setattr(f.watch, "api", lambda path: {"jobs": jobs})
    assert f.latest_archive(clock("28T23:32")) == 706
    jobs[1]["steps"][0]["conclusion"] = "skipped"
    with pytest.raises(ValueError):
        f.latest_archive(clock("28T23:32"))


@pytest.mark.parametrize("case", ["good","push","late","older","failure","queued","stale","missing",
                                  "independent","deploy","skipped","superseded","replaced","branch",
                                  "custom","mirror","build","receipt","sync","early_sync","pending","cancelled","rerun"])
def test_release_requires_current_jobs_receipt_and_served_manifests(monkeypatch, case):
    head, revision = "a"*40, "b"*40
    main, mirror = f.sha256(b"main").hexdigest(), f.sha256(b"mirror").hexdigest()
    monkeypatch.setenv("GITHUB_RUN_ID", "999")
    monkeypatch.setenv("GITHUB_SHA", head)
    def run(repo, branch, name, rid, at):
        return dict(id=rid, created_at=clock(at).isoformat(), updated_at=clock(at).isoformat(), head_sha=head,
                    path=".github/workflows/"+name+".yml", head_branch=branch, run_attempt=1,
                    head_repository={"full_name":repo}, event="schedule", status="completed", conclusion="success")
    latest = run(f.REPO,"master","pages",401,"28T20:37")
    old = run(f.REPO,"master","pages",400,"28T17:37")
    sync = run("pankagsaini/lab","main","sync",500,"28T22:47")
    history = [old, latest]
    if case=="push": latest["event"]="push"
    if case=="older": history.pop()
    if case in ("failure","cancelled"): latest["conclusion"]=case
    if case=="queued": latest["status"]="queued"
    if case=="stale": latest["head_sha"]="e"*40
    if case=="rerun": latest["run_attempt"]=2
    if case=="pending": sync["status"]="in_progress"
    if case=="sync": sync["conclusion"]="failure"
    if case=="early_sync": sync["created_at"]=sync["updated_at"]=clock("28T17:42").isoformat()
    jobs = [dict(id=101+i, name=n, run_id=401, run_attempt=1, conclusion="failure" if case==n else "success",
                 steps=[dict(name=s, conclusion="skipped" if case=="skipped" else "success")])
            for i,(n,s) in enumerate((("build","Record published dashboard digest"),
                                     ("deploy","Verify the dashboard data served by the custom domain"),
                                     ("independent","Replace only the disposable public build pointer")))]
    paths = {"git/ref/heads/master": {"object":{"sha":head if case!="branch" else "c"*40}},
             "git/ref/heads/public-site":{"object":{"sha":revision if case!="superseded" else "d"*40}},
             "actions/runs/401/jobs":{"jobs":jobs}}
    marker = f"2026-12-28T15:06:24Z VL_RELEASE 401 {head} {revision} {main} {mirror}\n"
    monkeypatch.setattr(f.watch,"runs",lambda flow:history)
    monkeypatch.setattr(f.watch,"api",paths.__getitem__)
    monkeypatch.setattr(f,"job_log",lambda rid:marker if case!="missing" else "")
    def get(url):
        if "api.github.com" in url:
            if case=="replaced": history.append(dict(latest,id=402))
            return json.dumps(dict(workflow_runs=[sync])).encode()
        if "delivery.txt" in url:
            return b"" if case=="receipt" else f"{revision}\n{mirror}\n500\n".encode()
        if "build.txt" in url: return b"old" if case=="build" else (revision+"\n").encode()
        if "volatilitylab.in" in url: return b"old" if case=="custom" else b"main"
        return b"old" if case=="mirror" else b"mirror"
    monkeypatch.setattr(f,"public_file",get)
    now = clock("29T09:27" if case=="late" else "28T23:17")
    if case in ("good","push"):
        assert "mirror run 500" in f.publication(now)
    else:
        with pytest.raises(ValueError):
            f.publication(now)


@pytest.mark.parametrize("case", ["verified","superseded","missing_log","old_sample","changed_cost","unconfirmed"])
def test_late_mirror_catchup_requires_the_original_evening_health(tmp_path, monkeypatch, case):
    now, receipts, recovery = session(monkeypatch,tmp_path)
    old = clock("28T23:56")
    fresh_health(tmp_path,old)
    before, after = cleanup()
    monkeypatch.setattr(f,"observation",lambda phase: before if phase=="before" else after)
    monkeypatch.setattr(f,"latest_archive",lambda instant:499)
    monkeypatch.setattr(f,"latest_snapshot",lambda instant:(500,recovery))
    monkeypatch.setattr(f.watch,"receipt",receipts.__getitem__)
    def publish(instant):
        if (instant == old and case=="superseded") or (instant.hour>=10 and instant.day==29 and case!="unconfirmed"):
            return "Verified delivery"
        raise ValueError()
    monkeypatch.setattr(f,"publication",publish)
    run = dict(id=999, path=".github/workflows/capture-health.yml", head_repository=dict(full_name=f.REPO),
               event="workflow_dispatch", head_branch="master", run_attempt=1, status="completed", conclusion="success",
               created_at=clock("28T23:54").isoformat(), updated_at=clock("28T23:58").isoformat())
    step = dict(name="Review the two December freeze checks from existing evidence",conclusion="success")
    jobs = dict(jobs=[dict(id=430,name="inspect",conclusion="success",steps=[step])])
    monkeypatch.setattr(f.watch,"api",lambda path: jobs if path.endswith("jobs") else run)
    sample = now if case=="old_sample" else old
    log = f"2026-12-28T18:26:00Z VL_CLOSING 999 {old.isoformat()} {sample.isoformat()} 4700000 4700000\n"
    monkeypatch.setattr(f,"job_log",lambda rid: "" if case=="missing_log" else log)
    comments, items = [], []
    def api(method,path,body=None,**kwargs):
        store=comments if "/comments" in path else items
        if method=="GET": return [store]
        if method=="PATCH":
            comments[0].update(body)
            return comments[0]
        store.append(dict(**body,number=77,id=91+len(store),user={"login":f.BOT},state="open"))
        return store[-1]
    f.deliver(old,tmp_path,api)
    assert (f.READY in comments[0]["body"]) == (case=="superseded")
    (tmp_path/"freeze-health.json").unlink()
    monkeypatch.setenv("GITHUB_RUN_ID","1000")
    if case=="changed_cost": after["usage"]["continuityCpuP99Us"]=50000
    for t in ("29T06:41","29T09:27"):
        f.deliver(clock(t),tmp_path,api)
        assert not any(f.READY in m["body"] for m in comments)
    for t in ("29T10:57","29T11:27","29T11:57"):
        f.deliver(clock(t),tmp_path,api)
    expected = f.READY if case in ("verified","superseded") else f.HOLD
    assert expected in comments[-1]["body"]
    assert sum(f.READY in m["body"] for m in comments) <= 1


def december_cleanup():
    before, after = cleanup()
    for report, t in ((before, "29T22:23"), (after, "30T06:14")):
        report.update(target="2026-12-24", started=clock(t).isoformat(),
                      finished=clock(t).isoformat(), warnings=[])
        report["probe"]["rowsRead"] = 27000
    after["baselineReads"] = 27000
    after.update(alerts=[f.audit.PREVIOUS_ALERT], evidence="review_required")
    after["usage"].update(day="2026-12-29", continuityErrors=52,
        releaseReview=dict(change="2026-12-29T14:55:00Z",
            before=dict(workerRequests=44000, continuityRequests=4500, continuityErrors=52),
            after=dict(workerRequests=1000, continuityRequests=500, retentionRequests=240,
                       retentionErrors=0, continuityErrors=0, retentionCpuP99Us=7200, continuityCpuP99Us=6500)))
    after["usage"]["cleanup"].update(open="2026-12-29T19:00:00Z", close="2026-12-29T23:00:00Z")
    for sym, (chains, books, iv) in f.audit.DECEMBER_COUNTS.items():
        for report in (before, after):
            cell = report["indices"][sym]
            cell["ivRows"] = iv
            cell["chains"].update(eligible=chains-1 if report is before else 0, protected=1)
            cell["books"].update(eligible=books if report is before else 0, protected=0)
        after["removed"][sym] = chains+books-1
    return before, after


def test_december_evidence_applies_only_to_exact_session():
    assert proof.content_review("2026-12-21") and proof.content_review("2026-12-24")
    assert not proof.content_review("2026-12-23")
    assert f.audit.verified_december_pair(*december_cleanup())


@pytest.mark.parametrize("field", ["date", "payload", "leftover", "probe_write", "id", "capacity", "late",
                                   "iv", "baseline", "threshold", "partial", "errors", "missing_worker", "cpu",
                                   "counts", "wrong_window", "early", "missing", "warning"])
def test_december_cleanup_does_not_pass_incomplete_observations(field):
    a, b = december_cleanup()
    row = b["indices"]["FINNIFTY"]
    m = b["usage"]
    if field == "date": a["target"] = "2026-12-21"
    if field == "payload": row["books"]["protectedHash"] = "8"*64
    if field == "leftover": row["chains"]["eligible"] = 1
    if field == "probe_write": b["probe"]["rowsWritten"] = 1
    if field == "id": b["baselineRun"] += 1
    if field == "capacity": b["storage"]["largestBytes"] = 400_000_000
    if field == "late": b["finished"] = clock("30T08:26").isoformat()
    if field == "iv": row["ivHash"] = "a"*64
    if field == "baseline": a["probe"]["rowsRead"] += 1
    if field == "threshold": m["cleanup"]["retentionCpuP99Us"] = 10000
    if field == "partial": m["status"] = "partial"
    if field == "errors": m["continuityErrors"] = 1
    if field == "missing_worker": m["cleanup"].pop("continuityCpuP99Us")
    if field == "cpu": m["cleanup"]["continuityCpuP99Us"] = 11001
    if field == "counts": a["indices"]["NIFTY"]["chains"]["eligible"] -= 1
    if field == "wrong_window": m["cleanup"]["open"] = "2026-12-29T20:00:00Z"
    if field == "early": a["started"] = clock("29T21:59").isoformat()
    if field == "missing": b["indices"].pop("SENSEX")
    if field == "warning": m["workerWarning"] = True
    with pytest.raises(ValueError):
        f.audit.verified_december_pair(a, b)


@pytest.mark.parametrize("bad", ["date", "change", "earlier", "after", "errors", "prior", "account",
                                  "zero", "day_cpu", "live_cpu", "live_count", "alert", "wrong_worker",
                                  "cleanup", "duplicate", "missing"])
def test_release_cannot_mask_daily_or_new_errors(bad):
    a, b = december_cleanup()
    m = b["usage"]
    assert f.audit.evidence(b) == "review_required"
    assert f.audit.verified_december_pair(a, b) and b["alerts"] == [f.audit.PREVIOUS_ALERT]
    split = m["releaseReview"]
    if bad == "date": b["target"] = "2026-12-23"
    if bad == "change": split["change"] = "2026-12-29T15:00:00Z"
    if bad == "earlier": split["before"]["continuityErrors"] = 51
    if bad == "after": split["after"]["continuityErrors"] = 1
    if bad == "errors": m["continuityErrors"] = 53
    if bad == "prior": split["before"]["continuityRequests"] += 1
    if bad == "account": split["after"]["workerRequests"] -= 1
    if bad == "zero": m["continuityErrors"] = 0
    if bad == "day_cpu": m["continuityCpuP99Us"] = 10000
    if bad == "live_cpu": split["after"]["retentionCpuP99Us"] = 10000
    if bad == "live_count": split["after"]["continuityRequests"] = 0
    if bad == "alert": b["alerts"] = []
    if bad == "wrong_worker": split["after"]["retentionErrors"] = 52
    if bad == "cleanup": m["cleanup"]["continuityErrors"] = 1
    if bad == "duplicate": b["alerts"] *= 2
    if bad == "missing": m.pop("releaseReview")
    with pytest.raises(ValueError):
        f.audit.verified_december_pair(a, b)
