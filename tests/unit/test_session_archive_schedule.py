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
    assert days == [first + timedelta(days=i) for i in range(5)] + [today - timedelta(days=1), today]
    current = {first.isoformat(): receipt, today.isoformat(): receipt}
    assert job.scan_days(current, today) == days  # A targeted latest import cannot jump a hole.
    assert job.scan_days(current, today, first) == [first]
    assert job.scan_days({}, today)[0] == first
    all_days = {(first + timedelta(days=i)).isoformat(): receipt for i in range(201)}
    assert job.scan_days(all_days, today) == [first] + [today - timedelta(days=i) for i in range(5, -1, -1)]
    all_days[str(first)] = dict(receipt, retryOn=str(today))
    assert job.scan_days(all_days, today)[0] == first + timedelta(days=1)
    assert job.scan_days(all_days, today, first) == [first]


def test_prior_failed_imports_rotate_and_known_holes_do_not_block_them():
    first = job.FIRST_SESSION
    today = first + timedelta(days=11)
    known_gap = {"digest": "ok", "coverage": {"NIFTY": {"bookMinutes": 380, "expectedMinutes": 391}}}
    rows = {str(first + timedelta(days=n)): row for n, row in enumerate([
        {"exchangeClosed": True}, known_gap, {"digest": "old", "pendingDailyClose": ["NIFTY"]},
        {"digest": None, "missing": ["NIFTY"]}, {"digest": "verified", "retryOn": str(today)},
    ])}
    pending = [first + timedelta(days=n) for n in (2, 3, 4)]
    assert job.import_backlog(rows, today) == pending
    assert job.scan_days(rows, today)[0] == pending[0]
    rows[str(pending[0])]["retryOn"] = str(today)
    assert job.scan_days(rows, today)[0] == pending[1]
    rows[str(pending[1])]["retryOn"] = str(today)
    assert job.scan_days(rows, today)[0] == today - timedelta(days=6)
    # An attempted retry is still outstanding until proof is saved.
    assert job.import_backlog(rows, today) == pending


def test_limit_scheduled_legacy_upgrades_and_allow_targeted_repair():
    first = job.FIRST_SESSION
    today = first + timedelta(days=8)
    old = {"digest": "v1", "coverageVersion": 1}
    state = {(first + timedelta(days=i)).isoformat(): old for i in range(8)}
    assert job.scan_days(state, today) == [today - timedelta(days=1), today]
    state[(today - timedelta(days=1)).isoformat()] = dict(old, coverageVersion=job.COVERAGE_VERSION)
    assert job.scan_days(state, today) == [today - timedelta(days=i) for i in (2, 1, 0)]
    assert job.scan_days(state, today, first) == [first]


def test_reimport_preserves_original_close_before_cas_revision(monkeypatch):
    def sessions(day, spans):
        def millis(t):
            return datetime.fromisoformat(day + "T" + t + ":00+05:30").timestamp() * 1000

        class Response:
            def raise_for_status(self):
                pass

            def json(self):
                return {"status": "success", "data": [
                    dict(exchange=ex, start_time=millis(start), end_time=millis(end))
                    for ex, start, end in spans]}

        monkeypatch.setattr(job.requests, "get", lambda *a, **kw: Response())
        return job.exchange_windows.__wrapped__(day)

    regular = [(ex, "09:15", "15:45") for ex in ("BFO", "NFO")]
    for day, expected in (("2026-12-04", 386), ("2026-12-07", 391)):
        rows = sessions(day, regular)
        assert set(rows) == {"NFO", "BFO"}
        for periods in rows.values():
            assert importer.minute_coverage(periods, set(), set(), ())["expectedMinutes"] == expected
            assert periods[0] == job.session_window(day)
    assert sessions("2026-12-04", []) == {}
    split = sessions("2026-12-04", [("BFO", "09:15", "10:00"), ("BFO", "14:00", "15:45")])
    assert set(split) == {"BFO"} and len(split["BFO"]) == 2 and split["BFO"][-1][1].minute == 45
    special = sessions("2026-12-04", [("NFO", "14:00", "15:45")])
    assert special["NFO"][0][1].minute == 45


def test_dated_split_session_changes_digest_and_excludes_break(monkeypatch):
    start = datetime(2026, 12, 11, 9, 15, tzinfo=job.IST)
    def at(n):
        return start + timedelta(minutes=n)
    rows = [(135, 195), (0, 45)]
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return dict(status="success", data=[dict(exchange="NFO", start_time=at(a).timestamp()*1000,
                                                      end_time=at(b).timestamp()*1000) for a,b in rows])
    monkeypatch.setattr(job.requests, "get", lambda *args, **kwargs: Response())
    date = start.date().isoformat()
    windows = job.exchange_windows.__wrapped__(date)
    assert windows["NFO"] == ((at(0), at(45)), (at(135), at(195)))
    native = {at(k) for a,b in rows for k in range(a,b+1)}
    row = importer.minute_coverage(windows["NFO"], native, native, [])
    assert row["expectedMinutes"] == row["bookMinutes"] == 107
    assert row["missingNativeRanges"] == [] and row["bookAtClose"]
    assert job.receipt_digest([], {}, date, windows) != job.receipt_digest([], {}, date, {"NFO": [(at(0), at(195))]})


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
                          "bookAtClose":True, "missingNativeRanges":[], "missingBookRanges":[],
                          "nativePoints":2, "atmTradePairs":2, "atmBookPairs":2, "atmTradePairsAt0922":0}
                    for sym in ("NIFTY","BANKNIFTY")}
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
    state = json.loads(original)
    state[str(day)]["coverageVersion"] = 1
    job.save(receipt, state)
    assert run(now) == [] and len(calls) == 3 and receipt.read_bytes() == original
    assert run(now) == [] and len(calls) == 3
    state = json.loads(original)
    del state[str(day)]["coverage"]["NIFTY"]["atmTradePairs"]
    job.save(receipt, state)
    assert run(now) == [] and len(calls) == 4 and receipt.read_bytes() == original
    saved_files = files.copy()
    files.clear()
    assert "Previously recorded" in run(now)[0]
    pending = json.loads(receipt.read_bytes())
    assert pending[str(day)].pop("retryOn") == str(day)
    assert pending == json.loads(original)
    files.extend(saved_files)
    assert run(now) == [] and receipt.read_bytes() == original


def test_legacy_listing_failure_does_not_block_current_or_lose_the_retry(tmp_path, monkeypatch):
    now = datetime(2026, 12, 14, 17, tzinfo=job.IST)
    old = str(job.FIRST_SESSION)
    state = tmp_path / "primary-imports.json"
    initial = {str(job.FIRST_SESSION + timedelta(days=n)): {"exchangeClosed": True} for n in range(1, 4)}
    initial[old] = {"digest": None, "missing": ["NIFTY"]}
    job.save(state, initial)
    attempted = []

    class Reader:
        def inventory(self, start, until):
            if start == old:
                attempted.append(start)
                if len(attempted) == 1:
                    raise ValueError("corrupt legacy listing")
            return {}

    @contextmanager
    def sources(groups):
        yield {"primary": Reader()}

    monkeypatch.setattr(job, "session_sources", sources)
    monkeypatch.setattr(job, "exchange_windows", lambda d: {})
    monkeypatch.setattr(job, "published_closes", lambda *a: {})

    def scan(at):
        errors = []
        job.process_group("primary", tmp_path, None, None, at, errors, set())
        return errors, json.loads(state.read_bytes())

    errors, saved = scan(now)
    assert errors and saved[old]["retryOn"] == str(now.date())
    assert saved["2026-12-13"]["exchangeClosed"]
    assert not scan(now)[0] and attempted == [old]
    errors, saved = scan(now + timedelta(days=1))
    assert not errors and attempted == [old, old] and saved[old]["exchangeClosed"]
    assert not job.import_backlog(saved, now.date() + timedelta(days=1))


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
    job.process_group("secondary", tmp_path, None, None, now + timedelta(days=2), errors, set())
    saved = json.loads((tmp_path / "secondary-imports.json").read_bytes())
    assert saved["2026-12-05"]["exchangeClosed"] and saved["2026-12-06"]["exchangeClosed"]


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
    for severe in [dict(row, bookAtClose=False), dict(row, bookMinutes=1, nativeMinutes=1)]:
        assert report(severe, {"NIFTY": severe})


def test_unavailable_legacy_asset_preserves_new_session_proof(tmp_path, monkeypatch, capsys):
    proof = tmp_path / "proof.json"
    folder = tmp_path / "replay"
    folder.mkdir()
    manifest = folder / "manifest.json"
    rows = [{"date": "2026-12-11", "symbol": s} for s in job.PRIMARY + job.SECONDARY]
    manifest.write_text(json.dumps({"sessions": rows}))
    monkeypatch.setattr(job, "BASE", folder)
    monkeypatch.setattr(job.sys, "argv", ["update", "--data", str(tmp_path), "--proof", str(proof)])
    monkeypatch.setattr(job, "fetch_json", lambda *a, **kw: {})
    monkeypatch.setattr(job, "process_group", lambda *a: None)
    monkeypatch.setattr(job, "storage_alerts", lambda: [])
    def missing_asset(*args):
        raise OSError("release unavailable")
    monkeypatch.setattr(job, "migrate_expiry_coverage", missing_asset)
    assert job.main() == 1
    assert "Legacy expiry coverage update pending" in capsys.readouterr().err
    assert json.loads(proof.read_bytes()) == sorted(rows, key=lambda r: r["symbol"])
    assert json.loads(manifest.read_bytes())["sessions"] == rows
