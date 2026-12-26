import gzip
from hashlib import sha256
import json
from pathlib import Path

import pytest
from scripts import restore_check as check


def fixture(fault=""):
    items, blobs = {}, {}

    def store(label, obj):
        data = gzip.compress(json.dumps(obj).encode())
        name = label+"-"+sha256(data).hexdigest()+".json.gz"
        blobs[name] = data
        items[name] = dict(size=str(len(data)), id=name, createdTime="2026-12-26")
        return name

    day = check.DAY
    report = dict(schema=1, day=day, through=None, source="cloudflare", indices={}, primaryMarks={})
    for sym in sorted(check.SYMBOLS):
        ref = dict(day=day, schema=1, symbol=sym)
        full = 389 if sym == "SENSEX" else 391
        row = dict(frontAvailable=full, completeSnapshotMinutes=full, expectedMinutes=391,
                   googleFallbackChains=5, missingFrontIV=["15:12", "15:23"] if full == 389 else [])
        report["indices"][sym] = row
        report["primaryMarks"][sym] = {"close":[11.5]}
        if fault == "hidden" and full == 389:
            row["missingFrontIV"] = []
        minutes = [[check.START+i*60000, {"reference":"D1"}] for i in range(391)]
        if fault == "duplicate":
            minutes[-1] = minutes[-2]
        label = day+"-"+sym
        file = store(label+"-verified", dict(ref, minutes=minutes, quality=row))
        row["verifiedArchive"] = file
        marks = {} if fault == "marks" else report["primaryMarks"][sym]
        desk = dict(ref, marks=marks, archive="other" if fault == "link" else file)
        if fault == "symbol":
            desk["symbol"] = "other"
        if fault == "counts":
            row["googleFallbackChains"] += 1
        row["primaryPack"] = store(label+"-desk", desk)
    if fault == "through":
        report["through"] = "10:30"
    if fault == "omitted":
        report["indices"].pop("SENSEX")
    name = store(day+"-report", report)
    if fault == "digest":
        blobs[name] = bytes(len(blobs[name]))
    if fault == "size":
        items[name]["size"] = check.MAX_FILE+1
    return items, blobs


@pytest.mark.parametrize("fault", ["", "hidden","duplicate","marks","link","symbol","counts",
                                   "through","omitted","digest","size"])
def test_restore(fault):
    items, blobs = fixture(fault)
    calls = []

    def get(key):
        calls.append(key)
        return blobs[key]

    if fault:
        with pytest.raises(ValueError):
            check.review(items, get)
    else:
        assert check.review(items, get) == (11,1953,25)
        assert len(calls) == 11
    assert len(set(calls)) == len(calls) <= 11


def test_denied_and_wrong_scope(monkeypatch, capsys):
    monkeypatch.setattr(check.probe, "request", lambda *_a, **_k:
                        dict(token_type="Bearer", access_token="never-show", scope="excess"))
    env = dict(VL_DRIVE_MODE="isolated", VL_ARCHIVE_READER=json.dumps(
        dict(client_id="mock",client_secret="mock",refresh_token="mock",role="reader")))
    assert check.main(env) == 1
    with pytest.raises(ValueError):
        check.reader(env)
    assert "never-show" not in capsys.readouterr().out


def test_restore_is_bounded_and_private():
    path = Path(__file__).resolve().parents[2]/".github/workflows/drive-preflight.yml"
    workflow = path.read_text()
    step = workflow.split("      - name: Restore", 1)[1]
    assert "if: inputs.restore_dec24" in step
    assert "VL_ARCHIVE_WRITER" not in step and "D1_" not in step
    assert "run: python3 -I -B scripts/restore_check.py" in step
    assert "default: false" in workflow and "upload-artifact" not in workflow

@pytest.mark.parametrize("fault", ["", "duplicate", "permissions", "more", "untrusted"])
def test_inventory_requires_exact_day_after_drive_search(monkeypatch, fault):
    stage = "staging012345"
    folder = dict(id="folder012345", name=check.identity.EOD, mimeType="application/vnd.google-apps.folder",
                  parents=[stage], trashed=False,
                  permissions=[dict(id="owner",role="owner",type="user"),dict(id="editor",role="writer",type="user")])
    pin = check.identity.permission_pin(stage, check.identity.EOD, folder["id"], folder, stage, writing=False)
    monkeypatch.setitem(check.identity.PINS, check.identity.EOD, pin)
    row = dict(folder, id="file0123456", mimeType="application/gzip", parents=[folder["id"]],
               name=check.DAY+"-report-"+"a"*64+".json.gz")
    other = dict(row, id="other123456", name="2026-12-18-report-"+"b"*64+".json.gz")
    if fault == "duplicate":
        other["name"] = row["name"]
    if fault == "permissions":
        other["trashed"] = True
    if fault == "untrusted":
        row["parents"] = ["wrong"]
    pages = iter([dict(files=[folder], incompleteSearch=False),
                  dict(files=[other, row], incompleteSearch=False, nextPageToken="next" if fault == "more" else None)])
    monkeypatch.setattr(check.probe, "request", lambda *a, **kw: next(pages))
    if fault:
        with pytest.raises(ValueError):
            check.inventory(stage, "mock")
    else:
        assert check.inventory(stage, "mock") == {row["name"]:row}
