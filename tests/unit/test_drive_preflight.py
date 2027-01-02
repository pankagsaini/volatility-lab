"""Offline permission probes. Never open a provider connection."""
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace

import pytest

from scripts import archive_access as access
from scripts import drive_preflight as probe

ENV = dict(DHAN_DRIVE_CLIENT_ID="mock-login", DHAN_DRIVE_CLIENT_SECRET="mock-secret",
           DHAN_DRIVE_REFRESH_TOKEN="mock-offline", SECONDARY_CAPTURE_DRIVE_FOLDER_ID="folder_secondary",
           VL_D1_ARCHIVE_FOLDER="folder_archive", DHAN_STAGING_FOLDER_ID="folder_checkpoint")


def test_exact_grants_are_needed_before_metadata(monkeypatch, capsys):
    calls = []
    allow_raw = ""
    from urllib.parse import parse_qs, urlsplit

    def fixture(name):
        return dict(mimeType=probe.FOLDER, id="folder_" + name, name=name,
                    parents=["folder_checkpoint"], trashed=False,
                    permissions=[dict(type="user", role=role, id=role) for role in ("owner", "writer")],
                    capabilities=dict(canListChildren=True, canEdit=True))

    def pin(name):
        item = fixture(name)
        return probe.permission_pin("folder_checkpoint", name, item["id"], item, "folder_checkpoint")

    monkeypatch.setattr(probe, "PINS", {name: pin(name) for name in probe.PINS})
    change = {}

    def exchange(host, path, *, fields=None, access=None):
        calls.append((host, path))
        if fields:
            assert host == "oauth2.googleapis.com" and path == "/token"
            return {"token_type":"Bearer", "access_token":fields["scope"], "scope":fields["scope"]}
        assert host == "www.googleapis.com" and "alt=media" not in path
        if path.startswith("/drive/v3/files?"):
            query = parse_qs(urlsplit(path).query)
            name = query["q"][0].split("name='")[1].split("'")[0]
            assert "permissions(" in query["fields"][0]
            item = fixture(name)
            if access == probe.DRIVE + "file":
                item.update(change)
            return {"incompleteSearch": False, "files": [item]}
        if access == probe.DRIVE+"file" and (not allow_raw or allow_raw not in path):
            raise probe.FolderInvisible
        return dict(id=path.split("?")[0].split("/")[-1], mimeType=probe.FOLDER,
                    trashed=False, capabilities=dict(canListChildren=True))

    monkeypatch.setattr(probe, "request", exchange)
    assert probe.main(ENV) == 0
    assert len(calls) == 10  # two OAuth exchanges and eight bounded metadata reads
    assert sum(path == "/token" for _, path in calls) == 2
    assert "scope-folders-and-exclusion-verified" in capsys.readouterr().out
    for change in (dict(id="folder_replaced"), dict(parents=["other"]), dict(permissions=[]),
                   dict(capabilities=dict(canListChildren=True, canEdit=False))):
        assert probe.main(ENV) != 0
    change = {}
    allow_raw = "folder_archive?"
    assert probe.main(ENV) != 0
    allow_raw = "folder_secondary?"
    assert probe.main(ENV) == 1
    assert "writer-sees-capture-folder" in capsys.readouterr().out
    for granted in ("", probe.DRIVE[:-1], access.READ_SCOPE + " " + access.WRITE_SCOPE):
        calls.clear()
        def broader(host, path, **kwargs):
            calls.append(path)
            return {"token_type":"Bearer", "access_token":"only-memory", "scope":granted}
        monkeypatch.setattr(probe, "request", broader)
        assert probe.main(ENV) != 0
        assert calls == ["/token", "/token"]
        assert capsys.readouterr().out.count("scope-unconfirmed") == 2


def test_rejected_metadata_never_logs_details(monkeypatch, capsys):
    def reject(host, path, *, fields=None, access=None):
        if fields:
            return {"token_type":"Bearer", "access_token":"only-memory", "scope":fields["scope"]}
        raise ValueError("mock-account mock-folder only-memory")
    monkeypatch.setattr(probe, "request", reject)
    assert probe.main(ENV) != 0
    output = capsys.readouterr()
    assert output.err == "" and "mock" not in output.out and "only-memory" not in output.out
    assert output.out.count("folder-check-unavailable") == 2


@pytest.mark.parametrize("code,label", [("invalid_scope", "scope-refused"),
                                        ("invalid_grant", "authorization-refused"),
                                        ("internal", "authorization-unavailable")])
def test_failure_stage_is_unambiguous_and_redacted(code, label, monkeypatch, capsys):
    from unittest.mock import Mock
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = 500 if code == "internal" else 400
    response.read.return_value = json.dumps(dict(error=code, error_description="mock-private")).encode()
    monkeypatch.setattr(probe, "HTTPSConnection", Mock(return_value=connection))
    assert probe.main(ENV) == 1
    output = capsys.readouterr()
    assert output.out.splitlines() == ["Reader " + label, "Writer " + label]
    assert output.err == "" and connection.request.call_count == 2


def test_writer_requires_limited_scope_on_each_refresh(monkeypatch):
    class Credential:
        def __init__(self, **options):
            assert options["scopes"] == [access.WRITE_SCOPE]
        def refresh(self, request):
            self.token = "test"
            self.granted_scopes = next(scopes)

    scopes = iter([[access.WRITE_SCOPE], [access.WRITE_SCOPE, access.READ_SCOPE]])
    monkeypatch.setitem(sys.modules, "google.oauth2.credentials", SimpleNamespace(Credentials=Credential))
    monkeypatch.setitem(sys.modules, "google.auth.transport.requests", SimpleNamespace(Request=object))
    monkeypatch.setattr(access, "grant", lambda role: {"refresh_token":"test"})
    writer = access.backup_credentials()
    with pytest.raises(ValueError, match="Unexpected"):
        writer.refresh(object())
    assert writer.token is None


def test_never_guess_a_grant_or_mix_modes():
    reader = dict(client_id="dummy", client_secret="dummy", role="reader", refresh_token="reader")
    writer = dict(reader, role="writer")
    env = dict(VL_DRIVE_MODE="isolated", VL_ARCHIVE_READER=json.dumps(reader))
    for invalid in [env, dict(ENV, **env), dict(env, VL_ARCHIVE_WRITER=json.dumps(writer)),
                    dict(ENV, VL_DRIVE_MODE="misspelled")]:
        with pytest.raises(ValueError):
            probe.settings(invalid)
    writer.update(refresh_token="writer")
    assert len(probe.settings(dict(env, VL_ARCHIVE_WRITER=json.dumps(writer)))) == 2


def test_every_archive_credential_job_checks_protected_origin_and_no_new_scheduler():
    folder = Path(__file__).resolve().parents[2] / ".github/workflows"
    readers = set()
    for path in folder.glob("*.yml"):
        source = path.read_text(encoding="utf-8")
        if "\njobs:\n" not in source:
            continue
        jobs = re.split(r"^  ([a-zA-Z0-9_-]+):\s*$", source.split("\njobs:\n", 1)[1], flags=re.M)
        for name, job in zip(jobs[1::2], jobs[2::2]):
            if not re.search(r"secrets\.(DHAN_DRIVE_|VL_ARCHIVE_|PAPER_DRIVE_READER_JSON)", job):
                continue
            readers.add((path.stem, name))
            start = job.split("steps:", 1)[0]
            assert "github.ref_protected" in start and "github.ref == 'refs/heads/master'" in start, path
            assert "github.repository == 'pankagsaini/volatility-lab'" in start, path
            if "secrets.DHAN_DRIVE_REFRESH_TOKEN" in job:
                assert "vars.VL_DRIVE_MODE == 'legacy'" in job, path
    assert readers == {
        ("dhan-options-backfill", "download"), ("drive-preflight", "verify"),
        ("pages", "build"), ("recover-archive-candles", "recover"),
        ("secondary-atm-iv", "download"), ("session-archive", "update"),
        ("skew-minute", "summarize"), ("snapshot-recovery", "recover"),
    }
    probe_job = (folder/"drive-preflight.yml").read_text()
    assert "on:\n  workflow_dispatch:" in probe_job and "schedule:" not in probe_job
    assert ": write" not in probe_job and "github.triggering_actor == github.repository_owner" in probe_job
    assert "python3 -I scripts/drive_preflight.py" in probe_job and "upload-artifact" not in probe_job


@pytest.mark.parametrize("status,reason,invisible", [
    (404,"notFound",True), (404,"other",False), (403,"notFound",False), (429,"rateLimitExceeded",False)])
def test_negative_control_requires_specific_drive_error(status, reason, invisible, monkeypatch):
    from unittest.mock import Mock
    connection = Mock()
    response = connection.getresponse.return_value
    response.status = status
    response.read.return_value = json.dumps(dict(error=dict(code=status,errors=[dict(reason=reason)]))).encode()
    monkeypatch.setattr(probe, "HTTPSConnection", Mock(return_value=connection))
    with pytest.raises(probe.FolderInvisible if invisible else ValueError):
        probe.request("www.googleapis.com", "/drive/v3/files/folder_secondary?fields=id", access="test")


@pytest.mark.parametrize("alias",["folder_secondary","folder_checkpoint","",None])
def test_distinct_archive_targets_before_contact(monkeypatch,alias):
    monkeypatch.setattr(probe,"request",lambda *a,**kw: pytest.fail("No grant exchange expected"))
    assert probe.main(dict(ENV,VL_D1_ARCHIVE_FOLDER=alias)) == 1
