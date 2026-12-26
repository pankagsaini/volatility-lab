"""Drive and broker boundaries tested without credentials or external traffic."""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import time
from unittest.mock import Mock

import pytest

from scripts import guarded_archive as guard
from scripts import recover_archive_gaps as job
from scripts.contract_reference import seed_ids
from scripts.dhan_options_downloader import DriveMirror


@pytest.fixture
def archive(tmp_path, monkeypatch):
    x = guard.GuardedArchive.__new__(guard.GuardedArchive)
    x.local_root = tmp_path
    x.history_name = "upstox-gap-candles"
    x.staging_id = "staging012345"
    x.history_id = "target0123456"
    x.service = Mock()
    folder = dict(id=x.history_id, name=x.history_name, mimeType=x.FOLDER_MIME, parents=[x.staging_id],
                  trashed=False, capabilities={"canEdit": True},
                  permissions=[dict(id="one", type="user", role="owner"), dict(id="two", type="user", role="writer")])
    pin = guard.permission_pin(x.staging_id, x.history_name, x.history_id, folder, x.staging_id)
    monkeypatch.setitem(guard.PINS, x.history_name, pin)
    item = dict(deepcopy(folder), id="file", name="NIFTY-2026-12-24.json.gz", parents=[x.history_id],
                mimeType="application/gzip", size="100", md5Checksum="a"*32)
    return x, folder, item, x.service.files.return_value.list.return_value.execute


@pytest.mark.parametrize("problem", ["folder", "role", "new-user", "anyone", "moved", "shortcut", "deleted",
                                    "wrong-file", "no-edit", "duplicate", "incomplete", "repeated", "missing"])
def test_drive_denies_unverified_inventory(archive, problem):
    x, folder, item, request = archive
    if problem == "folder":
        folder["id"] = "another012345"
    if problem == "role":
        item["permissions"][1]["id"] = "three"
    if problem == "new-user":
        item["permissions"].append(dict(id="third", type="user", role="reader"))
    if problem == "anyone":
        item["permissions"][1]["type"] = "anyone"
    if problem == "moved":
        item["parents"] = ["elsewhere"]
    if problem == "shortcut":
        item["mimeType"] = "application/vnd.google-apps.shortcut"
    if problem == "deleted":
        item["permissions"][0]["deleted"] = True
    if problem == "wrong-file":
        item["name"] = "publication-1.json.gz"
    if problem == "no-edit":
        item["capabilities"]["canEdit"] = False
    page = dict(files=[item] * (2 if problem == "duplicate" else 1), incompleteSearch=problem == "incomplete")
    if problem == "repeated":
        page["nextPageToken"] = "same"
    request.side_effect = [dict(files=[] if problem == "missing" else [folder]), page, page]
    with pytest.raises(ValueError):
        x._ensure_folder(x.staging_id, x.history_name)
        x._list_children(x.history_id)
    x.service.files.return_value.create.assert_not_called()
    x.service.files.return_value.update.assert_not_called()


def test_only_verified_item_can_be_transferred(archive, monkeypatch, tmp_path):
    x, folder, item, request = archive
    request.side_effect = [dict(files=[folder]), dict(files=[], nextPageToken="more"), dict(files=[item])]
    assert x._ensure_folder(x.staging_id, x.history_name) == x.history_id
    children = x._list_children(x.history_id)
    upload, download = Mock(return_value=item), Mock()
    monkeypatch.setattr(DriveMirror, "_upload_file", upload)
    monkeypatch.setattr(DriveMirror, "_download_file", download)
    path = tmp_path/item["name"]
    x._upload_file(x.history_id, path, item["mimeType"], children=children)
    x._download_file("file", path)
    children[path.name]["id"] = "another"
    with pytest.raises(ValueError):
        x._upload_file(x.history_id, path, item["mimeType"], children=children)
    with pytest.raises(ValueError):
        x._download_file("another", path)
    with pytest.raises(ValueError):
        x._download_file("file", tmp_path.parent/"escape")
    assert upload.call_count == download.call_count == 1


def test_eod_and_rotation_names_are_separate():
    name = "2026-12-24-MIDCPNIFTY-verified-" + "a"*64 + ".json.gz"
    assert guard.allowed_type("upstox-eod-recovery", name) == "application/gzip"
    assert guard.allowed_type("publication-checkpoints-v1", "publication-6.json.gz") == "application/gzip"
    assert guard.allowed_type("upstox-gap-candles", "settled.json") == "application/json"
    for invalid in (name, "publication-7.json.gz", "../publication-1.json.gz"):
        with pytest.raises(ValueError):
            guard.allowed_type("publication-checkpoints-v1", invalid)


DAY = "2026-12-24"
NOW = "2026-12-26"
TIME = "09:15"
ROW = [DAY+"T09:15:00+05:30", 15, 15, 14, 14, 1, 2]


@pytest.fixture
def review(tmp_path, monkeypatch):
    store = Mock()
    ids = seed_ids()
    tasks, proofs = [], {}
    for symbol in ("NIFTY", "BANKNIFTY"):
        grouped = {}
        for key, (sym, expiry, strike, kind) in ids.items():
            if sym == symbol:
                grouped.setdefault((expiry, strike), {})[kind] = key
        grid = [(e, k, kind, key) for (e, k), pair in [(k,v) for k,v in grouped.items() if len(v)==2][:25] for kind, key in pair.items()]
        assert len(grid) == 50
        proof = {"periods": [[ROW[0], DAY+"T09:16:00+05:30"]],
                 "grid": job.grid_digest(grid, {r[0] for r in grid})}
        proofs[DAY, symbol] = proof
        tasks.append((DAY, "primary", symbol, [TIME], 1, "digest"))
        instruments = {key: dict(wanted=[TIME], bars={}, unverifiedMinutes=[TIME], empty=[],
                                 contract=dict(expiry=e, strike=k, kind=kind)) for e, k, kind, key in grid}
        instruments[job.SPOT_TOKENS[symbol]] = dict(wanted=[TIME], bars={TIME:ROW}, empty=[], contract=dict(kind="index"))
        signature = [[TIME], "digest", hashlib.sha256(json.dumps(proof, sort_keys=True).encode()).hexdigest()]
        state = dict(plan=signature, indexWindow=[TIME], historyReady=True, source="Upstox", day=DAY,
                     symbol=symbol, interval="1 minute", timeBasis="bar start IST", fields=job.FIELDS,
                     instruments=instruments)
        job.save(tmp_path/"gap-candles"/f"{symbol}-{DAY}.json.gz", state)
    monkeypatch.setattr(job, "recovery_open", lambda *_: True)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path/"out"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path/"report"))
    return tmp_path, store, tasks, proofs, NOW


@pytest.mark.parametrize("limit,expected", [(3, 3), (job.REQUEST_LIMIT, 66)])
def test_no_evidence_stops_and_never_rewrites(review, monkeypatch, limit, expected):
    fetch = Mock(side_effect=lambda key, item, *_: {TIME:ROW} if item["contract"]["kind"] == "index" else None)
    monkeypatch.setattr(job, "download", fetch)
    job.late_review(*review, limit, time.monotonic()+30)
    assert fetch.call_count == expected
    review[1].write_verified.assert_not_called()
    assert (review[0]/"out").read_text().startswith("partial=")


def test_late_bar_is_additive_and_bound_to_the_original_key(review, monkeypatch):
    fetch = Mock(return_value={TIME: ROW})
    monkeypatch.setattr(job, "download", fetch)
    job.late_review(*review, 4, time.monotonic()+30)
    assert fetch.call_count == 4 and review[1].write_verified.call_count == 2
    for call in review[1].write_verified.call_args_list:
        path, state = call.args
        assert job.verify_checkpoint(state, path.name)["validated"] == 2
        assert state["counts"]["unverifiedInstrumentMinutes"] == 49
        assert state["instruments"][job.SPOT_TOKENS[state["symbol"]]]["bars"] == {TIME:ROW}


@pytest.mark.parametrize("reason", ["window", "index", "plan", "identity", "budget", "day"])
def test_late_review_refuses_unknown_evidence(review, monkeypatch, reason):
    from scripts import contract_reference
    fetch = Mock(return_value=None)
    monkeypatch.setattr(job, "download", fetch)
    if reason == "window":
        monkeypatch.setattr(job, "recovery_open", lambda *_: False)
    if reason == "identity":
        monkeypatch.setattr(contract_reference, "seed_ids", lambda: {})
    if reason == "plan":
        review[3][DAY, "NIFTY"]["grid"] = "other"
    if reason == "day":
        review[2].pop()
    with pytest.raises(ValueError):
        job.late_review(*review, job.REQUEST_LIMIT + int(reason == "budget"), time.monotonic()+30)
    assert fetch.call_count == int(reason == "index")
    review[1].write_verified.assert_not_called()


def test_late_conflict_never_replaces_existing_bar():
    item = dict(wanted=[TIME], bars={TIME:ROW}, unverifiedMinutes=[])
    with pytest.raises(ValueError):
        job.add_late_bars(item, [TIME], {TIME: [*ROW[:-1], 3]})
    assert item["bars"] == {TIME:ROW}


def test_owner_only_late_review_has_no_scheduled_activation():
    policy = (Path(__file__).parents[2]/".github/workflows/recover-archive-candles.yml").read_text()
    assert "(!inputs.review_exhausted ||" in policy
    assert "github.actor == github.repository_owner" in policy
    assert "github.triggering_actor == github.repository_owner" in policy
    assert "github.run_attempt == '1'" in policy and "inputs.day == '2026-12-24'" in policy
    assert "default: false" in policy and "inputs.review_exhausted || false" in policy
