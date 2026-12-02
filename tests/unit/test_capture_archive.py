import json

import pytest

from volatility_lab.ingestion import capture_archive as archive

DAY = "2026-11-23"


def name(time):
    return f"{DAY}_snapshot_{time}_complete.json.gz"


FOLDER = {"id": "folder", "mimeType": "application/vnd.google-apps.folder", "trashed": False,
          "capabilities": {"canListChildren": True}}


class Response:
    def __init__(self, value, status_code=200):
        self.chunks = value if isinstance(value, list) else [json.dumps(value).encode()]
        self.status_code = status_code

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def iter_content(self, chunk_size):
        yield from self.chunks


def test_drive_checks_directory_and_reads_every_page_including_empty(monkeypatch):
    params = []
    responses = iter([
        Response(dict(FOLDER, driveId="shared")),
        Response({"files": [], "nextPageToken": "next"}),
        Response({"files": [{"id": "id1", "name": name("091510"), "size": "45"}]}),
    ])

    def get(url, **kwargs):
        assert url.startswith("https://www.googleapis.com/drive/v3/files")
        assert kwargs["headers"]["Authorization"] == "Bearer token"
        assert kwargs["stream"] is True and kwargs["allow_redirects"] is False
        params.append(kwargs["params"])
        return next(responses)

    monkeypatch.setattr(archive.requests, "get", get)
    listed = list(archive.DriveReader("folder", "token").list_captures(DAY))
    assert listed == [archive.Capture(name("091510"), "id1", 45)]
    assert params[1]["q"] == "'folder' in parents and trashed = false"
    assert params[1]["driveId"] == "shared" and params[1]["corpora"] == "drive"
    assert params[2]["pageToken"] == "next"


@pytest.mark.parametrize("folder,page", [
    (dict(FOLDER, trashed=True), {}), (dict(FOLDER, id="wrong"), {}),
    (dict(FOLDER, capabilities={"canListChildren": False}), {}),
    (FOLDER, {"files": [], "incompleteSearch": True}),
])
def test_drive_empty_or_unavailable_is_fail_closed(monkeypatch, folder, page):
    responses = iter([Response(folder), Response(page)])
    monkeypatch.setattr(archive.requests, "get", lambda *a, **k: next(responses))
    with pytest.raises(RuntimeError):
        list(archive.DriveReader("folder", "test-token").list_captures(DAY))


def test_bounded_download_rejects_truncated_or_oversized_stream(tmp_path, monkeypatch):
    monkeypatch.setattr(archive, "MAX_ARCHIVE_BYTES", 5)
    monkeypatch.setattr(archive.requests, "get", lambda *a, **k: Response([b"abc", b"def"]))
    reader = archive.DriveReader("folder", "token")
    with pytest.raises(ValueError, match="archive limit"):
        reader.download(archive.Capture(name("091510"), "id"), tmp_path / "over")
    assert (tmp_path / "over").stat().st_size <= 5
    monkeypatch.setattr(archive.requests, "get", lambda *a, **k: Response([b"abc"]))
    with pytest.raises(RuntimeError, match="transfer was incomplete"):
        reader.download(archive.Capture(name("091510"), "id", size=4), tmp_path / "short")



def test_drive_token_rejects_untrusted_endpoint(tmp_path):
    credential = {"type": "service_account", "token_uri": "https://example.invalid/token"}
    with pytest.raises(ValueError, match="configuration"):
        archive.drive_token(credential, tmp_path)
    assert not list(tmp_path.iterdir())
