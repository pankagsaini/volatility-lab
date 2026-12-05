from datetime import datetime, timedelta
import json
from pathlib import Path
from contextlib import contextmanager

from scripts import update_session_archive as job


def test_after_close_retry_private_folders_and_skip_unchanged(tmp_path, monkeypatch):
    day = job.FIRST_SESSION
    now = datetime(2026, 12, 4, 16, 47, tzinfo=job.IST)
    end = now.replace(hour=15, minute=40)
    files = [{"name": "minute", "size": 100, "md5Checksum": "first"}]
    available = []
    calls = []

    class Reader:
        def inventory(self, start, until):
            return {str(day): files}

    @contextmanager
    def sources(groups):
        yield {groups[0]: Reader()}

    def convert(key, group, raw, output, baseline, candles, research, **kwargs):
        calls.append((key, group))
        return dict(availableSymbols=list(available), writtenSymbols=list(available), rejectedCaptures=[])

    monkeypatch.setattr(job, "session_sources", sources)
    monkeypatch.setattr(job, "exchange_windows", lambda d: {"NFO": (end.replace(hour=9), end)})
    monkeypatch.setattr(job, "published_closes", lambda *args: {"NIFTY": []})
    monkeypatch.setattr(job, "fetch_captures", lambda *args: None)
    monkeypatch.setattr(job, "import_sessions", convert)
    def run(at):
        errors = []
        job.process_group("primary", tmp_path, Path(), Path(), at, errors, set(), day)
        return errors

    assert run(end - timedelta(minutes=1)) == [] and not calls
    available.append("NIFTY")
    assert "BANKNIFTY" in run(now)[0] and len(calls) == 1
    assert "BANKNIFTY" in run(now)[0] and len(calls) == 1
    files.append({"name": "minute2", "size": 50, "md5Checksum": "second"})
    available.append("BANKNIFTY")
    assert run(now) == [] and len(calls) == 2
    receipt = tmp_path / "primary-imports.json"
    original = receipt.read_bytes()
    assert json.loads(original)[str(day)]["files"] == 2
    assert run(now) == [] and len(calls) == 2 and receipt.read_bytes() == original
    files.clear()
    assert "Previously recorded" in run(now)[0]


def test_weekend_without_captures_does_not_create_sessions(tmp_path, monkeypatch):
    class Reader:
        def inventory(self, *args):
            return {}
    @contextmanager
    def sources(groups):
        yield {"secondary": Reader()}
    monkeypatch.setattr(job, "session_sources", sources)
    monkeypatch.setattr(job, "exchange_windows", lambda d: {})
    monkeypatch.setattr(job, "published_closes", lambda *a: {})
    now = datetime(2026, 12, 5, 17, tzinfo=job.IST)
    errors = []
    job.process_group("secondary", tmp_path, None, None, now, errors, set(), now.date())
    assert not errors and not list(tmp_path.iterdir())
