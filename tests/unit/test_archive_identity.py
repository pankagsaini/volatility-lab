"""Verify the backup reader is confined to the same identities as its writer."""
from copy import deepcopy
from hashlib import sha256
import gzip
from unittest.mock import Mock

import pytest

from scripts import archive_identity as identity, recovered_observations as reader


@pytest.mark.parametrize("bad", ["", "wrong-parent", "other-folder", "writer", "public", "missing", "trashed",
                                 "alias", "duplicate", "repeated-page", "incomplete", "omitted", "mutated", "size"])
def test_read_guard_without_editor_authority(monkeypatch, bad):
    root, folder = "staging12345", "folder12345"
    payload = gzip.compress(b'{}')
    label = "2026-12-24-report"
    name = label+"-"+sha256(payload).hexdigest()+".json.gz"
    base = dict(id=folder, name=identity.EOD, mimeType="application/vnd.google-apps.folder", parents=[root],
                capabilities={"canEdit":False}, trashed=False,
                permissions=[dict(id="a", type="user", role="owner"), dict(id="b", type="user", role="writer")])
    pin = identity.permission_pin(root, identity.EOD, folder, base, root, writing=False)
    monkeypatch.setitem(identity.PINS, identity.EOD, pin)
    with pytest.raises(ValueError):
        identity.permission_pin(root, identity.EOD, folder, base, root)
    entry = dict(deepcopy(base), id="media123456", name=name, mimeType="application/gzip",
                 size=str(len(payload)), parents=[folder])
    if bad == "wrong-parent":
        entry["parents"] = [root]
    if bad == "other-folder":
        base["id"] = "unknown123456"
    if bad == "writer":
        entry["permissions"][1]["id"] = "bad"
    if bad == "public":
        base["permissions"].append(dict(type="anyone", role="reader"))
    if bad == "missing":
        entry.pop("permissions")
    if bad == "trashed":
        entry["trashed"] = True
    if bad == "alias":
        entry["mimeType"] = "application/vnd.google-apps.shortcut"
    if bad == "size":
        entry["size"] = "1"
    listing = dict(incompleteSearch=bad == "incomplete", files=[entry] * (2 if bad == "duplicate" else 1))
    if bad == "omitted":
        listing.pop("incompleteSearch")
    if bad == "repeated-page":
        listing.update(nextPageToken="again", files=[])
    pages = iter([dict(files=[base], incompleteSearch=False), listing, listing])
    urls = []

    def get(url, **kw):
        assert kw["allow_redirects"] is False
        urls.append(url)
        out = Mock(status_code=200)
        if url == reader.API:
            out.json.return_value = next(pages)
        else:
            assert url == reader.API+"/media123456"
            out.content = payload
        return out

    monkeypatch.setenv("DHAN_STAGING_FOLDER_ID", root)
    monkeypatch.setattr(reader, "existing_archive_token", lambda:"test")
    monkeypatch.setattr(reader.requests, "get", get)
    if not bad:
        files, load = reader.read_report(None)
        assert load(files[0], label) == {}
        assert len(urls) == 3
    else:
        with pytest.raises((ValueError, KeyError)):
            files, load = reader.read_report(None)
            if bad == "mutated":
                files[0]["id"] = "redirect123"
            load(files[0], label)
        assert urls.count(reader.API) == len(urls) - (bad == "size")
