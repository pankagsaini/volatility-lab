from datetime import datetime, timedelta
import json
from pathlib import Path
from contextlib import contextmanager

from scripts import update_session_archive as job
from scripts import import_replay_sessions as importer


def test_scheduled_scan_is_bounded_and_explicit_history_remains_repairable():
    first = job.FIRST_SESSION
    today = first + timedelta(days=200)
    receipt = {"missing": ["NIFTY"], "coverage": {}}
    days = job.scan_days({first.isoformat(): receipt}, today)
    assert days == [first + timedelta(days=i) for i in range(1, 8)]
    current = {first.isoformat(): receipt, today.isoformat(): receipt}
    assert job.scan_days(current, today) == [today - timedelta(days=i) for i in range(6, -1, -1)]
    assert job.scan_days(current, today, first) == [first]
    assert job.scan_days({}, today)[0] == first


def test_earlier_candle_only_tail_never_proves_a_live_book_or_close(tmp_path, monkeypatch):
    close = datetime(2026,12,4,15,40,tzinfo=job.IST)
    op = close.replace(hour=9,minute=15)
    native = {op + timedelta(minutes=n) for n in range(368)}
    candles = [{"at":(op+timedelta(minutes=n)).isoformat(),"source":importer.CANDLE} for n in range(368,386)]
    row = importer.minute_coverage((op,close),native,native,candles)
    assert row == {"expectedMinutes":386,"nativeMinutes":368,"bookMinutes":368,"candleOnlyMinutes":18,
                   "unresolvedMinutes":0,"unresolvedRanges":[],
                   "nativeClose":False,"bookAtClose":False,"missingBookRanges":["15:23–15:40"],"missingNativeRanges":["15:23–15:40"]}
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert not job.coverage_gaps("secondary","2026-12-04",{"SENSEX":row})
    assert "15:23–15:40" in summary.read_text(encoding="utf-8")
    assert job.coverage_gaps("secondary","2026-12-07",{"SENSEX":row})
    worse = dict(row, missingNativeRanges=["15:22–15:40"])
    assert job.coverage_gaps("secondary","2026-12-04",{"SENSEX":worse})
    assert job.needs_coverage_retry({"coverage":{"SENSEX":row}})


def test_books_require_positive_depth_source_and_event_time():
    end = datetime(2026,12,4,15,40,tzinfo=job.IST)
    mark = {"bid_price":10,"ask_price":11,"bid_qty":1,"ask_qty":1,"quote_source":"Upstox /v2/market-quote/quotes",
            "quote_timestamp":end.isoformat()}
    assert importer.timestamped_book({"market_data":mark},end)
    for updates in ({"bid_qty":0},{"ask_price":10},{"quote_source":""},{"quote_timestamp":"invalid"},
                    {"quote_timestamp":(end-timedelta(seconds=121)).isoformat()}):
        assert not importer.timestamped_book({"market_data":dict(mark,**updates)},end)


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
        coverage = {sym: {"expectedMinutes":2, "nativeMinutes":2, "bookMinutes":2,
                          "bookAtClose":True, "missingBookRanges":[]} for sym in ("NIFTY","BANKNIFTY")}
        return dict(availableSymbols=list(available), writtenSymbols=list(available), rejectedCaptures=[], coverage=coverage)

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


def test_previous_receipt_suppresses_only_known_gaps(tmp_path, monkeypatch):
    summary = tmp_path / "log"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    row = dict(expectedMinutes=391, nativeMinutes=389, bookMinutes=389, bookAtClose=True,
               missingNativeRanges=["10:38", "12:34"], missingBookRanges=["10:38", "12:34"])
    previous = {"NIFTY": row}
    def report(current, prior=previous):
        return job.coverage_gaps("primary", "2026-12-10", {"NIFTY": current}, prior)
    assert report(row, None)
    assert not report(row)
    assert "10:38" in summary.read_text() and "Previously reported" in summary.read_text()
    assert not report(dict(row, nativeMinutes=390, bookMinutes=390,
                           missingNativeRanges=["10:38"], missingBookRanges=["10:38"]))
    assert report(dict(row, missingBookRanges=["10:38", "14:15"]))
    assert report(dict(row, missingNativeRanges=["10:38", "14:15"]))
    assert report(dict(row, bookMinutes=388))
    assert report(dict(row, expectedMinutes=392))
    assert report(dict(row, bookMinutes=0))
