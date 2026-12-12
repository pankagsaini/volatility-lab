from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
import base64
import hashlib
import json

import pytest
from scripts import continuity as ops, publication_backup as backup

NOW = datetime(2026, 12, 14, 18, 30, tzinfo=ops.IST)


def test_disabled_and_out_of_scope(monkeypatch):
    command = Mock()
    monkeypatch.setattr(ops, "command", command)
    monkeypatch.setattr(ops.watch, "api", Mock(side_effect=[
        {"state": "disabled_manually"}, {"state": "disabled_inactivity"}, {"state": "active"}]))
    assert not ops.enabled(ops.PAGES)
    assert ops.enabled(ops.IV)
    command.assert_called_once_with(ops.IV, "enable")
    with pytest.raises(ValueError):
        ops.enabled("dhan-options-backfill.yml")


def test_runs_and_cooldowns():
    assert ops.page_cutoff(NOW).hour == 17
    assert ops.page_cutoff(NOW.replace(hour=8, minute=31)).hour == 20
    def due(minutes, status="completed", result="success"):
        stamp = (NOW - minutes * ops.MINUTE).isoformat()
        return ops.due([dict(status=status, created_at=stamp, updated_at=stamp, conclusion=result)],
                       NOW, NOW - ops.HOUR, 15 * ops.MINUTE)
    assert due(61) and not due(58)
    assert not due(95, "in_progress") and not due(120, "queued")
    assert not due(10, result="failure") and due(30, result="failure")


def test_five_index_evidence_and_gaps():
    day = NOW.date().isoformat()
    expected = {"NFO": NOW, "BFO": NOW}
    receipts = {g: {day: {"digest": "hash", "coverage": {s: {"missingNativeRanges": []} for s in group}}}
                for g, group in ops.GROUPS.items()}
    saved = [{"symbol": s, "date": day, "points": 385, "sha256": "a" * 64}
             for group in ops.GROUPS.values() for s in group]
    assert ops.replay_audit(expected, receipts, saved, saved) == (set(), set(), {})
    receipts["primary"][day]["coverage"]["NIFTY"]["missingNativeRanges"] = ["09:32"]
    receipts["secondary"][day]["pendingDailyClose"] = ["SENSEX"]
    missing, stale, gaps = ops.replay_audit(expected, receipts, saved, saved[:-1])
    assert missing == {(day, "SENSEX")} and stale == {(day, saved[-1]["symbol"])}
    assert gaps == {day: {"NIFTY": "hash"}}


def test_expiry_hints_never_include_secrets():
    def token(days):
        exp = int((NOW + timedelta(days=days)).timestamp())
        return "private." + base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode() + ".private-sentinel"
    assert not ops.credential_alerts(NOW, {"UPSTOX_ANALYTICS_TOKEN": token(90)})
    result = ops.credential_alerts(NOW, {"UPSTOX_ANALYTICS_TOKEN": token(10), "AUTH_WARNING":"true",
                                         "DRIVE_EXPIRES_ON":"2026-12-28"})
    assert len(result) == 3 and "private-sentinel" not in str(result) and "private." not in str(result)
    assert ops.credential_alerts(NOW, {"UPSTOX_ANALYTICS_TOKEN":"opaque"})


def seed(root):
    for name in backup.FILES:
        p = root / name
        p.parent.mkdir(exist_ok=True, parents=True)
        p.write_bytes(b'{"day":1}')
    (root / backup.FILES[2]).write_text(hashlib.sha256(b'{"day":1}').hexdigest())


def test_private_rotation_readback_and_cold_restore(tmp_path):
    root = tmp_path / "runner"
    seed(root)
    blobs, index = {}, {}
    mirror = Mock(history_id="private")
    mirror._list_children.return_value = index
    def upload(folder, path, mime, children):
        raw = blobs[path.name] = path.read_bytes()
        item = index[path.name] = {"size":len(raw), "md5Checksum":hashlib.md5(raw).hexdigest(),
                                    "id":path.name, "modifiedTime":"2026-12-14"}
        return item
    mirror._upload_file.side_effect = upload
    mirror._download_file.side_effect = lambda name, dest: dest.write_bytes(blobs[name])
    backup.sync("save", root, mirror, tmp_path, NOW)
    assert list(blobs) == ["publication-0.json.gz"]
    index["publication-1.json.gz"] = dict(index["publication-0.json.gz"], id="bad", modifiedTime="2026-12-15")
    blobs["bad"] = b"corrupt"
    cold = tmp_path / "cold"
    backup.sync("restore", cold, mirror, tmp_path, NOW)
    assert backup.pack(root) == backup.pack(cold)
    (cold / backup.FILES[0]).write_bytes(b'{"day":2}')
    backup.sync("restore", cold, mirror, tmp_path, NOW)
    assert (cold / backup.FILES[0]).read_bytes() == b'{"day":2}'
    (root / backup.FILES[1]).write_bytes(b'{"day":3}')
    with pytest.raises(ValueError):
        backup.pack(root)
    with pytest.raises(ValueError):
        backup.restore(cold, {"../leak": b"{}"})
    blobs["publication-0.json.gz"] = b"bad"
    with pytest.raises(ValueError):
        backup.sync("restore", cold, mirror, tmp_path, NOW)


def test_production_check_integrates_with_watchdog(tmp_path, monkeypatch):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW
    monkeypatch.setattr(ops, "datetime", Clock)
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setattr(ops, "credential_alerts", lambda *args: [])
    monkeypatch.setenv("UPSTOX_ANALYTICS_TOKEN", "fixture")
    monkeypatch.setattr(ops, "enabled", lambda name: True)
    monkeypatch.setattr(ops, "sessions", lambda day: {"BFO": [], "NFO":[]})
    monkeypatch.setattr(ops, "targets", lambda now: (None, {}))
    monkeypatch.setattr(ops, "replay_audit", lambda *args: (set(), set(), {}))
    monkeypatch.setattr(ops, "fetch", lambda *args: {"sessions":[]})
    monkeypatch.setattr(ops.watch, "receipt", lambda group: {})
    def api(path, **kwargs):
        if "artifacts" in path:
            return {"artifacts":[dict(name="verified-publication-backup", expired=False, workflow_run={"head_branch":"master"}, created_at=NOW.isoformat())]}
        if "cache" in path:
            return {"active_caches_size_in_bytes": 4000}
        return {"sessions":[]}
    monkeypatch.setattr(ops.watch, "api", api)
    monkeypatch.setattr(ops.watch, "runs", lambda name: [{"display_title":"Cloudflare backup", "created_at":NOW.isoformat()}]
                        if name == "capture-health.yml" else
                        [dict(id=1, status="completed", conclusion="success",
                              created_at=(NOW - timedelta(hours=5)).isoformat(), updated_at=(NOW - timedelta(hours=5)).isoformat())]
                        if name == ops.PAGES else [])
    called = Mock()
    monkeypatch.setattr(ops, "command", called)
    assert ops.main() == 0
    assert [call.args[0] for call in called.call_args_list] == [ops.DRIVE, ops.PAGES]
    assert json.loads((tmp_path / "continuity.json").read_bytes()) == []

def test_optional_token_requires_real_candle_evidence(monkeypatch):
    assert ops.credential_alerts(NOW, {}) == []
    day = NOW.date()
    source = Mock(return_value={"status":"success", "data":{"candles":[[NOW.isoformat(), 1, 1, 1, 1, 0, 0]]}})
    monkeypatch.setattr(ops, "fetch", source)
    ops.probe_candles(day, day + timedelta(days=1))
    assert source.call_args.args[0].endswith(f"/minutes/1/{day}/{day}")
    with pytest.raises(ValueError):
        ops.probe_candles(day - timedelta(days=1), day)
    source.return_value = {"status":"success", "data":{"candles":[]}}
    with pytest.raises(ValueError):
        ops.probe_candles(day, day)
