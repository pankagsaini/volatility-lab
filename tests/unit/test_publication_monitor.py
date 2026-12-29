"""Hermetic replay of GitHub read interruptions. No network, credentials or owner messages."""
import json
from pathlib import Path
import subprocess
from unittest.mock import Mock
from urllib.error import HTTPError

import pytest

from scripts import capture_health_issue as owner
from scripts import check_capture_health as health
from scripts import publication_monitor as monitor
from scripts import weekly_health as weekly


def http(code, **headers):
    return HTTPError("https://example.invalid/PRIVATE", code, "SECRET", headers, None)


@pytest.fixture
def delays(monkeypatch):
    calls = []
    monkeypatch.setattr(monitor.time, "sleep", calls.append)
    monkeypatch.setenv("GH_TOKEN", "DO_NOT_LOG")
    return calls


@pytest.mark.parametrize("name", [*monitor.PUBLIC, monitor.CALENDAR])
def test_transient_retry_same_document_and_no_disclosure(name, delays, monkeypatch, capsys):
    raw = Mock(side_effect=[http(503), http(429)])
    cli = Mock(return_value=subprocess.CompletedProcess([], 0, b'{"verified":true}', b''))
    monkeypatch.setattr(monitor.subprocess, "run", cli)
    assert monitor.read(name, raw) == {"verified": True}
    assert delays == [2, 5] and raw.call_count == 2
    cli.assert_called_once()
    assert cli.call_args.args[0][2] == f"repos/{monitor.REPO}/contents/{name}?ref=public-site"
    log = capsys.readouterr().out + str(cli.call_args)
    assert "HTTP 503" in log and "HTTP 429" in log
    assert not any(w in log for w in ("PRIVATE", "SECRET", "DO_NOT_LOG"))


@pytest.mark.parametrize("exc", [http(401), http(403), http(404), ValueError(), json.JSONDecodeError("x", "", 0)])
def test_permanent_failure_or_invalid_document_is_immediate(delays, exc):
    with pytest.raises(type(exc)):
        monitor.read("index-research.json", Mock(side_effect=exc))
    assert not delays


def test_cli_access_errors_and_invalid_data_are_immediate(delays, monkeypatch):
    call = Mock(return_value=subprocess.CompletedProcess([], 1, b"", b"gh: test (HTTP 403)"))
    monkeypatch.setattr(monitor.subprocess, "run", call)
    with pytest.raises(HTTPError) as err:
        monitor.read("live_state.json", Mock(side_effect=TimeoutError))
    assert err.value.code == 403
    call.return_value = subprocess.CompletedProcess([], 0, b'[]', b"")
    with pytest.raises(ValueError):
        monitor.contents("live_state.json")
    with pytest.raises(ValueError):
        monitor.contents("../other")
    assert call.call_count == 2


@pytest.mark.parametrize("exc", [http(429), http(403, **{"X-RateLimit-Remaining": "0"})])
def test_throttling_skips_second_raw_read(exc, delays, monkeypatch):
    raw = Mock(side_effect=exc)
    alternate = Mock(return_value={"ok": True})
    monkeypatch.setattr(monitor, "contents", alternate)
    assert monitor.read(monitor.CALENDAR, raw) == {"ok": True}
    assert delays == [5] and raw.call_count == 1 and alternate.call_count == 1


def test_only_numeric_live_status_can_reach_the_owner(monkeypatch):
    now = health.datetime.now(health.IST)
    live = {ex: now for ex in health.EXCHANGES}
    response = Mock(return_value=b'[["primary", "HTTP 503"]]')
    monkeypatch.setattr(health.subprocess, "check_output", response)
    assert "HTTP 503" in health.delivery_checks({}, now, live)[0]
    response.return_value = b'[["primary", "HTTP 503 SECRET"]]'
    with pytest.raises(ValueError):
        health.delivery_checks({}, now, live)


def test_local_failure_and_non_github_routes_cannot_be_deferred(delays, monkeypatch):
    monkeypatch.delenv("GROUP_PUBLIC_READS", raising=False)
    monkeypatch.delenv("GH_TOKEN")
    with pytest.raises(monitor.Unavailable) as caught:
        monitor.read(monitor.CALENDAR, Mock(side_effect=[http(504), TimeoutError(), http(502)]))
    assert not monitor.defer(caught.value) and delays == [2, 5]
    monkeypatch.setenv("GROUP_PUBLIC_READS", "true")
    assert not monitor.defer(http(503))
    raw = Mock(side_effect=http(503))
    monkeypatch.setattr(health, "urlopen", raw)
    with pytest.raises(HTTPError):
        health.fetch("https://example.invalid/live_state.json")
    assert raw.call_count == 2


@pytest.mark.parametrize("stamp,extra", [
    ("2026-12-29T07:45:00+05:30", ["freeze_review=due"]),
    ("2026-12-30T07:45:00+05:30", []),
])
def test_simultaneous_live_fault_and_publication_interruption(tmp_path, monkeypatch, stamp, extra):
    # A scheduled review can share the output file. Don't depend on the runner's clock.
    instant = health.datetime.fromisoformat(stamp)
    clock = Mock(wraps=health.datetime)
    clock.now.return_value = instant
    monkeypatch.setattr(health, "datetime", clock)
    name = "index-research.json"
    output = tmp_path / "output"
    monkeypatch.setenv("GROUP_PUBLIC_READS", "true")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.setattr(health, "endpoints", lambda: {name: "file", "primary latest": "live"})
    monkeypatch.setattr(health, "targets", lambda now: ({}, {}))
    monkeypatch.setattr(health, "delivery_checks", lambda *a: ["Cloudflare public feed overdue"])

    def read(label, url):
        if label == name:
            raise monitor.Unavailable(label)
        raise http(503)

    monkeypatch.setattr(health, "read_document", read)
    report = tmp_path / "capture-health.json"
    assert health.main(["--report-only", "--report", str(report)]) == 1
    assert output.read_text().splitlines() == ["publication_interrupted=true", *extra]
    assert json.loads(report.read_text()) == ["Cloudflare public feed overdue", "primary latest unreadable (HTTP 503)"]
    monkeypatch.setattr(health, "endpoints", lambda: {name: "file"})
    monkeypatch.setattr(health, "delivery_checks", lambda *a: [])
    assert health.main(["--report-only", "--report", str(report)]) == 0
    assert json.loads(report.read_text()) == []
    assert not (tmp_path / "freeze-health.json").exists()


class History:
    def __init__(self):
        self.steps = {}
        self.issues = []
        self.writes = []

    def __call__(self, method, path, body=None, paginate=False):
        assert path.startswith("repos/" + monitor.REPO + "/")
        if "/workflows/" in path:
            return {"workflow_runs": [
                dict(id=i, status="completed", conclusion="success", head_repository=dict(full_name=monitor.REPO),
                     head_branch="master", path=".github/workflows/capture-health.yml")
                for i in reversed(self.steps)]}
        if "/jobs" in path:
            steps = self.steps[int(path.split("/runs/")[1].split("/")[0])]
            return {"jobs": [dict(name="inspect", steps=[dict(name=k, conclusion=v) for k, v in steps.items()])]}
        if method == "GET":
            assert paginate
            return [[i for i in self.issues if i["state"] == "open"]]
        self.writes.append(method)
        if method == "POST":
            issue = dict(number=len(self.issues)+1, state="open", user=dict(login=weekly.BOT))
            self.issues.append(issue)
        else:
            assert method == "PATCH"
            issue = self.issues[int(path.split("/")[-1])-1]
        issue.update(body)
        issue["assignees"] = [{"login": monitor.REPO.split("/")[0]}]
        return issue

    def sample(self, interrupted):
        key = len(self.steps)+1
        monitor.reconcile_reads(interrupted, self, key)
        self.steps[key] = {monitor.INTERRUPTED: "success" if interrupted else "skipped",
                           monitor.CLEAR: "skipped" if interrupted else "success"}


def test_isolated_errors_quiet_consecutive_one_issue_healthy_closes_and_resets():
    api = History()
    api.sample(False)
    for _ in range(13):
        api.sample(True)
        api.sample(False)
    assert not api.writes
    api.sample(True)
    api.steps[len(api.steps)+1] = {monitor.INTERRUPTED: "skipped", monitor.CLEAR: "skipped"}
    api.sample(True)
    api.sample(True)
    assert api.writes == ["POST"] and monitor.ALERT in api.issues[0]["body"]
    assert any(api.issues[0]["body"].startswith(m) for m in weekly.INCIDENTS)
    api.sample(False)
    api.sample(False)
    api.sample(True)
    assert api.writes == ["POST", "PATCH"] and api.issues[0]["state"] == "closed"


def test_26_to_28_december_sequence_if_all_read_errors_exhaust_transient_retries():
    # Index in chronological order through 10:11 IST. Old logs have no status codes.
    api = History()
    interrupted = {52, 57, 66, 74, 115, 116, 117, 122, 124, 133, 139, 147, 164, 174}
    for i in range(183):
        api.sample(i in interrupted)
        if i in (116, 117):
            assert api.issues[0]["state"] == "open"
    assert api.writes == ["POST", "PATCH"] and api.issues[0]["state"] == "closed"


def test_missing_history_cannot_hide_a_failure_or_reset_on_same_run():
    api = History()
    api.steps[77] = {monitor.CLEAR: "success"}
    monitor.reconcile_reads(True, api, 77)
    assert api.writes == ["POST"] and "evidence unavailable" in api.issues[0]["body"]


def test_pending_read_never_clears_existing_alert_or_delays_live_issue():
    api = History()
    owner.reconcile(monitor.REPO, ["published file stale"], api=api)
    owner.reconcile(monitor.REPO, [], api=api, keep_unverified=True)
    assert api.writes == ["POST"]
    owner.reconcile(monitor.REPO, ["live capture stalled"], api=api, keep_unverified=True)
    assert api.writes == ["POST", "PATCH"]
    assert "live capture stalled" in api.issues[0]["body"] and "published file stale" in api.issues[0]["body"]
    api.sample(False)
    assert api.issues[0]["state"] == "open"


def test_workflow_receipts_and_freeze_gate():
    job = (Path(__file__).parents[2] / ".github/workflows/capture-health.yml").read_text().split("\n  inspect:\n")[1]
    assert job.count('GROUP_PUBLIC_READS: "true"') == 2
    for name in (monitor.INTERRUPTED, monitor.CLEAR):
        assert job.count("- name: "+name+"\n") == 1
    assert job.count("KEEP_UNVERIFIED:") == 2
    for step in ("captures", "continuity"):
        key = "steps."+step+".outputs.publication_interrupted"
        assert key+" == 'true'" in job and key+" != 'true'" in job
    assert "steps.publication_clear.outcome == 'success' && job.status || 'failure'" in job
