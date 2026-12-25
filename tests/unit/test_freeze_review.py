"""A dated decision needs a real cleanup and complete session, even for green jobs."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path
import sqlite3

import pytest

from scripts import freeze_review as f, retention_proof as proof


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
    after.update(phase="after", run=102, baselineRun=101, started=clock("27T06:14").isoformat(),
                 finished=clock("27T06:15").isoformat(), removed={}, outcomes={},
                 evidence="removal_and_usage_verified",
                 usage=dict(day="2026-12-26", status="available", d1RowsRead=420000, d1RowsWritten=33000,
                            workerRequests=45000, retentionRequests=240, retentionErrors=0,
                            retentionCpuP99Us=8000, continuityErrors=0, continuityRequests=5000,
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
