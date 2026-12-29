"""Offline integration of post-close evidence, Google imports and issue lifecycle."""
from copy import deepcopy
from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from scripts import archive_watchdog as watch, capture_health_issue as issue, continuity
from scripts import recovery_evidence as link, update_session_archive as archive, weekly_health as weekly


DAY = "2026-12-28"
NOW = datetime.fromisoformat(DAY+"T17:35:00+05:30")
FILES = [dict(name="day",size=100,md5Checksum="a"*32)]
WINDOW = [(NOW.replace(hour=9, minute=15), NOW.replace(hour=15,minute=45))]


def snapshot():
    rows = {sym: dict(expectedMinutes=391, frontAvailable=391, completeSnapshotMinutes=391,
                      googleFallbackChains=2, verifiedArchive=f"{DAY}-{sym}-verified-{'c'*64}.json.gz",
                      primaryPack=f"{DAY}-{sym}-desk-{'d'*64}.json.gz") for sym in link.SYMBOLS}
    return dict(day=DAY, through=None, indices=rows, source="cloudflare", findings=[],
                inventory={k:link.inventory(DAY, k, FILES) for k in watch.GROUPS}, primaryMarks=dict.fromkeys(rows))


def run():
    return dict(head_branch="master", event="schedule", display_title="Full snapshot", created_at=NOW.isoformat(),
                id=10, head_repository=dict(full_name=link.REPO),status="completed", conclusion="success",
                path=".github/workflows/snapshot-recovery.yml")


def proof(report=None, newer=None):
    step = link.evidence(report or snapshot())
    api = Mock(side_effect=[dict(workflow_runs=[run()]+([newer] if newer else [])),
                            dict(jobs=[dict(name="recover",conclusion="success"),
                                       dict(name="notify",conclusion="success",steps=[dict(name=step,conclusion="success")])])])
    return link.recent(NOW,api)


def coverage(*gaps):
    return dict(nativeMinutes=391-len(gaps), bookMinutes=391-len(gaps), expectedMinutes=391, nativeClose=True,
                bookAtClose=True, missingBookRanges=list(gaps), missingNativeRanges=list(gaps))


def receipt(*gaps):
    return dict(digest="a"*64,files=1,missing=[],pendingDailyClose=[],
                coverage={s:coverage(*gaps) for s in watch.GROUPS["primary"]},
                recoveryProof={s:dict(grid="a"*64,periods=[["09:15","15:30"]]) for s in watch.GROUPS["primary"]})


def apply(row, files=FILES, findings=None, prior=None):
    return archive.apply_review("primary",DAY,row,files,dict.fromkeys(row["coverage"],WINDOW),prior,
                                proof(findings).get(DAY))


def test_healthy_combined_snapshot_retires_only_optional_candles():
    row = receipt("09:48","12:06")
    before = deepcopy(row)
    assert apply(row)
    assert watch.covered_by_primary(DAY,row)
    assert row["coverage"] == before["coverage"]
    sources = {"primary":{DAY:row}, "secondary":{}}
    assert continuity.history_sources(sources,DAY) == {}
    assert watch.session_action(NOW,NOW.date(),set(row["coverage"]),sources.__getitem__,lambda _:[],lambda *_:False) is None
    row["digest"] = "b"*64
    assert not watch.covered_by_primary(DAY,row)
    assert set(continuity.history_sources(sources,DAY)) == set(row["coverage"])


@pytest.mark.parametrize("condition", ["first","exit","end","large","changed","hash","pending","missing"])
def test_no_suppression_for_new_risks(condition):
    gaps = dict(first=["09:15"], exit=["15:15"], end=["15:45"], large=["10:01","11:02","12:03"])
    row = receipt(*gaps.get(condition,["09:48"]))
    if condition == "missing":
        row["missing"] = ["NIFTY"]
    if condition == "pending":
        row["retryOn"] = DAY
    files = [dict(FILES[0],size=101)] if condition=="hash" else FILES
    prior = receipt("10:14")["coverage"] if condition=="changed" else None
    assert not apply(row,files,prior=prior)
    assert not watch.covered_by_primary(DAY,row)


@pytest.mark.parametrize("change", [
    dict(status="in_progress"),dict(conclusion="failure"),dict(head_branch="untrusted"),
    dict(head_repository=dict(full_name="other/other")),dict(path="other.yml")])
def test_stale_success_cannot_mask_newer_missing_evidence(change):
    assert not proof(newer=dict(run(),id=11,**change))


def test_dated_gaps_stay_visible_and_partial_or_invalid_proofs_cannot_retire():
    report = snapshot()
    assert not link.evidence(dict(report, through="14:00"))
    assert not link.evidence(dict(report, findings=["read failure"]))
    assert not link.evidence(dict(report, inventory={}))
    report["indices"]["SENSEX"].update(frontAvailable=389, completeSnapshotMinutes=389)
    assert not link.evidence(report)
    report["recordedGaps"] = {"SENSEX":["15:12","15:23"]}
    assert proof(report)[DAY]["full"] == 1953
    assert not apply(receipt("09:48"), findings=report)


def test_only_newer_matching_terminal_receipt_quiets_history(monkeypatch):
    source = receipt("09:48")
    reports = dict(primary={DAY:source},secondary={})
    sources = continuity.history_sources(reports,DAY)
    key = watch.pass_name(DAY,sources,True)
    current = dict(candidates={DAY:key},runs=[7,9])
    old = f"- {DAY} historical recovery incomplete (NIFTY). [Source](https://github.com/pankagsaini/volatility-lab/actions/runs/6)"
    status = {key+"-archived":7, key+"-incomplete":9}

    def api(method, url):
        name = url.split("=")[-1]
        rows = [] if name not in status else [dict(name=name,expired=False,workflow_run=dict(id=status[name]))]
        return dict(artifacts=rows)
    monkeypatch.setattr(watch,"api", lambda url:api("GET",url))
    runs = [dict(run(),id=i) for i in (7,9)]
    for cleared in (False,True):
        if cleared:
            status[key+"-archived"],status[key+"-incomplete"] = 9,7
        findings = continuity.historical_status(DAY,sources,NOW+timedelta(days=1),reports,runs)
        assert bool(findings) != cleared
        retained = issue.retain_candle_findings(link.REPO,old,["other issue"],current,api)
        assert (retained == ["other issue"]) == cleared


def test_weekly_uses_dated_evidence_and_keeps_interrupted_work_separate(monkeypatch):
    sources = dict(primary={DAY:receipt("09:48")},secondary={})
    item = dict(run(),updated_at=NOW.isoformat())
    monkeypatch.setattr(link,"recent",lambda *_:{DAY:dict(full=1953,expected=1955,fallback=11,run=20)})
    monkeypatch.setattr(watch,"api",lambda *_:dict(workflow_runs=[item]))
    monkeypatch.setattr(watch,"receipt_run",lambda name,runs:10 if name.endswith("-archived") else None)
    output = " ".join(weekly.recovery_notes(NOW,NOW.date(),sources))
    assert "1953/1955" in output and "11 Google" in output and "2 recorded" in output
    assert "Unreturned bars" in output


@pytest.mark.parametrize("day", ["2026-12-28", "2026-12-29"])
def test_owner_exception_requires_exact_immutable_pack_and_findings(monkeypatch, day):
    from hashlib import sha256

    report = snapshot()
    assert day in link._ACCEPTED
    report["day"] = day
    for row in report["indices"].values():
        for key in ("verifiedArchive", "primaryPack"):
            row[key] = row[key].replace(DAY, day)
    report["findings"] = [day+" FINNIFTY missingFrontIV 09:15", day+" MIDCPNIFTY missingOptionBookMinutes 12:55"]
    packs = sorted(row[k] for row in report["indices"].values() for k in ("verifiedArchive", "primaryPack"))
    signature = sha256("\n".join(packs + report["findings"]).encode()).hexdigest()
    assert not link.accepted_incident(report)
    monkeypatch.setitem(link._ACCEPTED, day, signature)
    report["findings"].reverse()
    assert link.accepted_incident(report)
    assert link.evidence(report) is None
    assert report["findings"]
    for change in (dict(source="other"), dict(through="14:22"), dict(day="2026-12-30"),
                   dict(primaryMarks={}), dict(findings=report["findings"][:1]),
                   dict(findings=report["findings"] + [day+" source missing"]),
                   dict(findings=report["findings"] * 2)):
        assert not link.accepted_incident(dict(report, **change))
    for symbol in link.SYMBOLS:
        for field in ("verifiedArchive", "primaryPack"):
            changed = deepcopy(report)
            name = changed["indices"][symbol][field]
            changed["indices"][symbol][field] = name.rsplit("-", 1)[0] + "-" + "a"*64 + ".json.gz"
            assert not link.accepted_incident(changed)


@pytest.mark.parametrize("label", ["candle check is overdue.", "candles pending.", "candle recovery pending."])
def test_old_candle_status_requires_newer_dated_evidence(label):
    body = f"- {DAY} historical {label} No matching completion receipt."
    key = "upstox-checked-2026-12-28-6489c7bc277b472b1cf6-history-v5"
    evidence = dict(candidates={DAY: key}, runs=[2, 3, 4])
    stamps = {key+"-progress": 3, key+"-archived": 2}

    def api(method, url):
        assert method == "GET"
        name = url.split("=")[-1]
        rows = [dict(name=name, expired=False, workflow_run=dict(id=stamps[name]))] if name in stamps else []
        return dict(artifacts=rows)

    def verify():
        return issue.retain_candle_findings(link.REPO, body, ["fresh alert"], evidence, api)

    assert verify() == ["fresh alert", body[2:]]
    stamps[key+"-archived"] = 5  # Untrusted or unfinished run.
    assert verify() == ["fresh alert", body[2:]]
    stamps[key+"-archived"] = 4
    assert verify() == ["fresh alert"]
    evidence["candidates"][DAY] = key.replace("6489", "6488")
    assert verify() == ["fresh alert", body[2:]]
