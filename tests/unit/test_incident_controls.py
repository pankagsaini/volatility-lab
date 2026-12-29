"""Replay incident transitions with no remote requests or owner notifications."""
from datetime import datetime, timezone, timedelta
import json

import pytest
from scripts import capture_health_issue as issues, check_capture_health as health, weekly_health as weekly

REPO = weekly.REPO
WARN = "Cloudflare public feed failed for primary (mixed). Google backup verified."
URGENT = "Urgent · Cloudflare public feed failed for primary (mixed) and backup unverified."


class Inbox:
    def __init__(self):
        self.rows = []
        self.comments = []

    def __call__(self, method, path, data=None, paginate=False):
        if method == "GET":
            if paginate:
                return [[r for r in self.rows if r["state"] == "open"]]
            assert "state=closed" in path
            return [r for r in self.rows if r["state"] == "closed"]
        if path.endswith("/comments"):
            self.comments.append(data)
            return data
        if method == "POST":
            self.rows.append(dict(user=dict(login=weekly.BOT), state="open", number=len(self.rows)+1))
            row = self.rows[-1]
        else:
            row = self.rows[int(path.split("/")[-1])-1]
        row.update(data)
        if "assignees" in data:
            row["assignees"] = [dict(login=x) for x in data["assignees"]]
        if row["state"] == "closed":
            row["closed_at"] = datetime.now(timezone.utc).isoformat()
        return row


def test_same_day_reuse_and_escalation():
    api = Inbox()
    for _ in range(5):
        issues.reconcile(REPO, [WARN], api=api)
        issues.reconcile(REPO, [], api=api)
    assert len(api.rows) == 1
    issues.reconcile(REPO, [WARN], api=api)
    for _ in range(4):
        issues.reconcile(REPO, [URGENT], api=api)
    assert len(api.rows) == len(api.comments) == 1
    assert api.rows[0]["state"] == "open" and URGENT in api.rows[0]["body"]


@pytest.mark.parametrize("mutation", [
    {"closed_at":"2025-10-01T01:05:00Z"}, {"user":{"login":"someone"}}, {"locked":True},
    {"state_reason":"not_planned"}, {"pull_request":{}}, {"body":"different issue"}
])
def test_unrelated_and_dated_issues_stay_closed(mutation):
    api = Inbox()
    issues.reconcile(REPO, [WARN], api=api)
    issues.reconcile(REPO, [], api=api)
    api.rows[0].update(mutation)
    issues.reconcile(REPO, [WARN], api=api)
    assert [r["state"] for r in api.rows] == ["closed","open"]


def test_weekly_closures_are_aggregates():
    inbox = Inbox()
    issues.reconcile(REPO, [WARN], api=inbox)
    issues.reconcile(REPO, [], api=inbox)
    end = datetime.now(weekly.IST).date()
    rows = inbox.rows + [dict(inbox.rows[0], number=7,closed_at=(datetime.now(weekly.IST)-timedelta(days=7)).isoformat())]
    bulletin = weekly.summary({g:{} for g in weekly.GROUPS}, rows, end)
    assert "Monitoring tickets closed this week · 1" in bulletin and WARN not in bulletin


def test_unverified_backup_never_delays_dual_failure(monkeypatch):
    now = datetime(2026,12,29,11,59,2,tzinfo=health.IST)
    def read(command, *, input, **opts):
        assert not any(json.loads(input)["backup"].values())
        return b'[["secondary","IV"]]'
    monkeypatch.setattr(health.subprocess,"check_output",read)
    findings=health.delivery_checks({},now,dict.fromkeys(health.EXCHANGES,now-health.LIVE_GRACE))
    assert len(findings)==1 and findings[0].startswith("Urgent") and "secondary" in findings[0]


def test_recovery_handoff_cannot_lose_the_gap(tmp_path,monkeypatch):
    inbox = Inbox()
    monkeypatch.setenv("GITHUB_REPOSITORY",REPO)
    monkeypatch.setenv("RECOVERY_DAY","2026-12-28")
    monkeypatch.setenv("RECHECKED_GAP_DAY","2026-12-28")
    monkeypatch.setenv("CHECK_OUTCOME","success")
    dest = tmp_path/"alerts.json"
    args=["--recovery","--report",str(dest)]
    dest.write_text('["2026-12-28 FINNIFTY incomplete evidence. Front IV 390/391, complete 390/391. Keep gaps excluded."]')
    assert issues.main(args,api=inbox) == 0
    dest.write_text("[]")
    assert issues.main(args,api=inbox) == 1
    assert inbox.rows[0]["state"]=="open" and "390/391" in inbox.rows[0]["body"]
    monkeypatch.delenv("RECHECKED_GAP_DAY")
    monkeypatch.delenv("RECOVERY_DAY")
    assert issues.main(args,api=inbox) == 1
