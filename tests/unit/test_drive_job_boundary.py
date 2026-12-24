"""Owner issue reconciliation keeps the existing full-session receipt contract."""
import json
from pathlib import Path

import pytest

from scripts import capture_health_issue as issue, recovery_handoff as transfer


def test_recovery_job_permissions():
    workflow = (Path(__file__).resolve().parents[2]/".github/workflows/snapshot-recovery.yml").read_text()
    recovery, notify = workflow.split("\n  notify:\n")
    assert "issues: write" not in recovery and "GH_TOKEN:" not in recovery and "secrets." in recovery
    assert "secrets." not in notify and "issues: write" in notify
    assert "needs: recover" in notify and "!inputs.through" in notify
    assert "needs.recover.result == 'failure'" in notify
    assert 'printf \'%s\' "$RECOVERY_FINDINGS"' in notify
    assert "Reconcile owner alert for missing data, collector outages or storage" in notify
    assert "needs.recover.outputs.repeated" in notify
    assert "actions/upload-artifact" not in workflow


@pytest.mark.parametrize("repeat", [False,True])
def test_normal_and_repeated_snapshot_alerts(tmp_path, monkeypatch, repeat):
    day = "2026-12-24"
    alerts = [day + " SENSEX incomplete evidence. Front IV 389/391, complete 389/391. Keep gaps excluded.",
              day + " SENSEX missingFrontIV 15:12, 15:23"]
    env = {"RECOVERY_DAY":day, "RUNNER_TEMP":str(tmp_path), "GITHUB_OUTPUT":str(tmp_path/"output"),
           "RECHECKED_GAP_DAY":day if repeat else ""}
    (tmp_path/"alerts.json").write_text(json.dumps(alerts))
    transfer.handoff(env)
    out = dict(line.split("=", 1) for line in (tmp_path/"output").read_text().splitlines())
    assert set(out) == {"findings", "day", "repeated"}
    assert json.loads(out["findings"]) == alerts
    result = []
    monkeypatch.setattr(issue, "reconcile", lambda repo, findings, *args, **kwargs: result.append((findings,kwargs)))
    for k,v in dict(GITHUB_REPOSITORY="test/lab", RECOVERY_DAY=out["day"], RECHECKED_GAP_DAY=out["repeated"],
                    REQUESTED_RECOVERY_DAY="", CHECK_OUTCOME="success").items():
        monkeypatch.setenv(k,v)
    report = tmp_path/"received.json"
    report.write_text(out["findings"])
    assert issue.main(["--recovery","--report",str(report)]) == int(not repeat)
    assert result[-1][0] == alerts and not result[-1][1]["incomplete"]
    report.write_text("")
    assert issue.main(["--recovery","--report",str(report)]) == 1
    assert result[-1][1]["incomplete"]


@pytest.mark.parametrize("invalid", [["line\nsecond"], ["x"*50000], {}, [None]])
def test_malformed_alerts_stop_before_handoff(tmp_path, invalid):
    (tmp_path/"alerts.json").write_text(json.dumps(invalid))
    with pytest.raises(ValueError):
        transfer.handoff(dict(RUNNER_TEMP=str(tmp_path), GITHUB_OUTPUT=str(tmp_path/"output"), RECOVERY_DAY="2026-12-24"))
    assert not (tmp_path/"output").exists()
