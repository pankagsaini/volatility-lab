from hashlib import md5

import pytest
from scripts import replay_capture_source as source


DAY = "2026-12-04"
PAYLOAD = b"sample capture"
MD5 = md5(PAYLOAD, usedforsecurity=False).hexdigest()


def row(time="152226", status="complete", day=DAY, **changes):
    return {
        **{
            "name": f"{day}_snapshot_{time}_{status}.json.gz",
            "id": f"id-{time}",
            "size": str(len(PAYLOAD)),
            "md5Checksum": MD5,
        },
        **changes,
    }


def listing(monkeypatch, *pages):
    reader = source.ReplayReader("folder", "token")
    requests = []
    answers = iter(pages)

    def metadata(file_id, params):
        requests.append(dict(params))
        if file_id:
            assert file_id == "folder"
            return {
                "id": file_id,
                "mimeType": "application/vnd.google-apps.folder",
                "driveId": "shared",
                "trashed": False,
                "capabilities": {"canListChildren": True},
            }
        return next(answers)

    monkeypatch.setattr(reader, "_metadata", metadata)
    return reader, requests


def test_inventory_complete_partial_empty_pages_and_bounds(monkeypatch):
    last = row()
    first = row("091606", "partial")
    reader, args = listing(
        monkeypatch,
        {"files": [{"name": "status.json"}, row(day="2026-12-05"), last], "nextPageToken": "p2"},
        {"files": [], "nextPageToken": "p3"},
        {"files": [dict(last, id="another-copy"), first, row(day="2026-12-03")], "nextPageToken": "older"},
    )
    assert reader.inventory(DAY, DAY) == {DAY: [dict(first, size=len(PAYLOAD)), dict(last, size=len(PAYLOAD))]}
    assert [p.get("pageToken") for p in args] == [None, None, "p2", "p3"]
    assert args[1]["q"] == "'folder' in parents and trashed = false"
    assert args[1]["orderBy"] == "name desc" and args[1]["driveId"] == "shared"


@pytest.mark.parametrize(
    ("pages", "error"),
    [
        ([{"files": [], "incompleteSearch": True}], "Incomplete"),
        ([{"files": [], "nextPageToken": "x"}, {"files": [], "nextPageToken": "x"}], "repeated"),
        ([{"files": [row(), row(id="another-file", md5Checksum="1" * 32)]}], "Conflicting"),
        ([{"files": [row(md5Checksum="")]}], "checksum"),
        ([{"files": [row(size="0")]}], "size"),
        ([{"files": [row(id="../file")]}], "identity"),
    ],
)
def test_inventory_fails_closed(monkeypatch, pages, error):
    reader, _ = listing(monkeypatch, *pages)
    with pytest.raises((source.DriveUnavailable, ValueError), match=error):
        reader.inventory(DAY, DAY)


def test_empty_drive_objects_leave_real_gaps_and_allow_verified_peers(monkeypatch, capsys):
    private = "private-object-id"
    empty = row("092126", id=private, size="0", md5Checksum=md5(b"", usedforsecurity=False).hexdigest())
    other = row("092328", size="0", md5Checksum=empty["md5Checksum"])
    peer = row("092328", id="nonempty")
    later = row("092428")
    reader, _ = listing(monkeypatch, {"files": [later, other], "nextPageToken": "more"},
                        {"files": [peer, empty]})
    assert reader.inventory(DAY, DAY) == {DAY: [dict(f, size=len(PAYLOAD)) for f in (peer, later)]}
    warnings = capsys.readouterr().out
    assert warnings.count("::warning::") == 2 and private not in warnings
    assert "no usable copy" in warnings and "separate nonempty" in warnings
    with pytest.raises(ValueError, match="Only empty"):
        listing(monkeypatch, {"files": [empty]})[0].inventory(DAY, DAY)
    for bad in (dict(empty, size=False), dict(empty, id="../bad"), dict(empty, md5Checksum="")):
        with pytest.raises(ValueError):
            listing(monkeypatch, {"files": [bad, later]})[0].inventory(DAY, DAY)
    with pytest.raises(ValueError, match="size"):
        source.checked_capture(empty)


def test_fetch_retries_interruption_and_reuses_only_verified_files(tmp_path, monkeypatch):
    reader = source.ReplayReader("folder", "token")
    calls = []
    capture = row()
    name = capture["name"]
    (tmp_path / name).write_bytes(b"x" * len(PAYLOAD))

    def download(receipt, destination):
        assert receipt.name == name and receipt.md5 == MD5 and not destination.exists()
        calls.append(receipt.file_id)
        destination.write_bytes(b"cut off" if len(calls) == 1 else PAYLOAD)
        if len(calls) == 1:
            raise source.DriveUnavailable("read interrupted")

    monkeypatch.setattr(reader, "download", download)
    monkeypatch.setattr(source.time, "sleep", lambda _: None)
    for _ in range(2):
        assert source.fetch_captures(reader, DAY, tmp_path, [capture]) == [tmp_path / name]
    assert calls == [capture["id"], capture["id"]]
    assert (tmp_path / name).read_bytes() == PAYLOAD
    assert list(tmp_path.iterdir()) == [tmp_path / name]


def test_fetch_integrity_error_preserves_previous_bytes(tmp_path, monkeypatch):
    reader = source.ReplayReader("folder", "token")
    name = row()["name"]
    (tmp_path / name).write_bytes(b"old download")

    def bad_media(receipt, destination):
        destination.write_bytes(b"different data")
        raise RuntimeError("Drive capture changed")

    monkeypatch.setattr(reader, "download", bad_media)
    with pytest.raises(RuntimeError, match="capture changed"):
        source.fetch_captures(reader, DAY, tmp_path, [row()])
    assert (tmp_path / name).read_bytes() == b"old download"
    assert list(tmp_path.iterdir()) == [tmp_path / name]


@pytest.mark.parametrize("rows", [[row(day="2026-12-03")], [row(), row()], [row(name="../outside.json.gz")]])
def test_fetch_rejects_incorrect_or_duplicate_names(tmp_path, rows):
    with pytest.raises(ValueError):
        source.fetch_captures(None, DAY, tmp_path, rows)
    assert not list(tmp_path.iterdir())


def test_credentials_selected_per_group_independently(monkeypatch):
    monkeypatch.setenv("SECONDARY_CAPTURE_DRIVE_FOLDER_ID", "secondary-id")
    monkeypatch.delenv("CAPTURE_DRIVE_READER_JSON", raising=False)
    monkeypatch.setattr(source, "existing_archive_token", lambda: "secondary-token")
    with source.session_sources(("secondary",)) as readers:
        assert list(readers) == ["secondary"]
        assert readers["secondary"].folder_id == "secondary-id"
    monkeypatch.setenv("CAPTURE_DRIVE_READER_JSON", '{"type":"service_account"}')
    monkeypatch.setenv("CAPTURE_DRIVE_FOLDER_ID", "primary-id")
    monkeypatch.setattr(source, "existing_archive_token", lambda: pytest.fail("wrong credential"))
    monkeypatch.setattr(source, "drive_token", lambda credential, path: "primary-token")
    with source.session_sources(("primary",)) as readers:
        assert list(readers) == ["primary"]
        assert readers["primary"].folder_id == "primary-id"


def test_long_catchup_refreshes_only_once_before_expiry(monkeypatch):
    now = [100]
    renewals = []
    monkeypatch.setattr(source.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(source.DriveReader, "_response", lambda self, *args: self._token)

    def renew():
        renewals.append(now[0])
        return "renewed-token"

    reader = source.ReplayReader("folder", "initial-token", renew)
    assert reader._response("", {}) == "initial-token"
    now[0] += 3100
    assert reader._response("", {}) == reader._response("", {}) == "renewed-token"
    assert renewals == [3200]


def test_download_is_bound_to_current_complete_inventory(monkeypatch, tmp_path):
    file = row()
    reader, _ = listing(monkeypatch, {"files":[file]}, {"files":[], "incompleteSearch":True})
    sent = []
    monkeypatch.setattr(source.DriveReader, "download", lambda _, c, target: sent.append(c))
    def read(item):
        reader.download(source.checked_capture(item), tmp_path/"unused")
    with pytest.raises(ValueError, match="inventory"):
        read(file)
    reader.inventory(DAY, DAY)
    read(file)
    for changed in (dict(id="different-id"), dict(size="20"), dict(md5Checksum="0"*32),
                    dict(name=row("121212")["name"])):
        with pytest.raises(ValueError, match="inventory"):
            read(dict(file, **changed))
    with pytest.raises(source.DriveUnavailable):
        reader.inventory(DAY, DAY)
    with pytest.raises(ValueError, match="inventory"):
        read(file)
    assert sent == [source.checked_capture(file)]
