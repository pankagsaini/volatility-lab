from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest

from scripts import archive_watchdog as job


FRIDAY = "2026-12-11"
SATURDAY = "2026-12-12"


def at(day, hm):
    return datetime.fromisoformat(f"{day}T{hm}:00+05:30")


def market(day):
    hours = [(at(day, "09:15"), at(day, "15:45"))] if day.isoformat() == FRIDAY else []
    return {"NFO": hours, "BFO": hours}


def receipt(group):
    coverage = {s: {"missingNativeRanges": []} for s in job.GROUPS[group]}
    return {FRIDAY: {"digest": "verified", "coverage": coverage, "missing": []}}


def with_gap(group):
    saved = receipt(group)
    if group == "primary":
        saved[FRIDAY]["coverage"]["NIFTY"]["missingNativeRanges"] = ["10:34"]
    return saved


def run(when, status="completed", conclusion="success"):
    return dict(status=status, conclusion=conclusion, created_at=when.isoformat(), updated_at=when.isoformat())


def test_missed_schedule_after_close_and_next_morning():
    history = [run(at(FRIDAY, "09:52"), conclusion="failure")]
    for now in (at(FRIDAY, "17:15"), at(SATURDAY, "00:09"), at(SATURDAY, "08:00")):
        assert job.decide(now, lambda g: {}, lambda w: history, market) == (job.ARCHIVE, FRIDAY)
    for now in (at(FRIDAY, "15:45"), at(FRIDAY, "17:14")):
        assert job.decide(now, lambda g: {}, lambda w: [], market) is None


@pytest.mark.parametrize("case", [
    "verified", "special", "regular", "weekend", "same_day", "too_old", "stale", "one_open",
    "settlement_only", "no_timings", "future_segment", "missing_exchange", "offline", "duplicated",
    "bad_status", "unverified_year", "timing_error",
])
def test_daytime_recovery_requires_positive_evidence_for_both_exchanges(monkeypatch, case):
    now = at({"regular":"2026-12-24", "weekend":"2026-12-26", "special":"2025-10-21",
              "unverified_year":"2028-01-26"}.get(case, "2026-12-25"), "12:00")
    target = now.date() - timedelta(days={"same_day":0, "too_old":8}.get(case, 1))
    record = dict(date=now.date().isoformat(), holiday_type="TRADING_HOLIDAY",
                  closed_exchanges=["BFO","NFO","NSE","BSE"], open_exchanges=[])
    times = {"NFO":[], "BFO":[]}
    if case == "stale":
        record["date"] = "2026-12-24"
    if case == "one_open":
        record["open_exchanges"] = ["BFO"]
    if case == "settlement_only":
        record["holiday_type"] = "SETTLEMENT_HOLIDAY"
    if case == "missing_exchange":
        record["closed_exchanges"].remove("BFO")
    if case == "no_timings":
        times.pop("NFO")
    if case == "future_segment":
        times["BFO"] = [(now+timedelta(hours=4),now+timedelta(hours=5))]
    calendar = Mock(return_value=times, side_effect=TimeoutError if case == "timing_error" else None)
    request = Mock(return_value=dict(status="error" if case=="bad_status" else "success",
                                     data=[record] * (2 if case=="duplicated" else 1)),
                   side_effect=TimeoutError if case=="offline" else None)
    monkeypatch.setattr(job,"fetch",request)
    assert job.confirmed_holiday(target, now, calendar) is (case=="verified")
    if case in ("regular","special","weekend","same_day","too_old","unverified_year"):
        calendar.assert_not_called()
        request.assert_not_called()


def test_holiday_dispatch_keeps_cooldowns_and_terminal_receipts(monkeypatch):
    today, day = "2026-12-25", "2026-12-24"
    now = at(today, "12:00")
    def calendar(d):
        pairs = [(at(day, "09:15"),at(day, "15:45"))] if str(d)==day else []
        return {"NFO":pairs,"BFO":pairs}
    def receipt(group):
        return {day: dict(digest="d", files=1, missing=[],
                          coverage={s:dict(missingNativeRanges=["10:38"] if s=="NIFTY" else [])
                                    for s in job.GROUPS[group]},
                          recoveryProof={"NIFTY":dict(grid="x",periods=[[1,2]])})}
    verify = Mock(return_value=True)
    monkeypatch.setattr(job,"confirmed_holiday",verify)
    def dispatch(age, terminal=False):
        return job.decide(now, receipt, lambda w:[run(now-timedelta(minutes=age))], calendar, lambda *_:terminal)
    assert dispatch(25) is None and dispatch(31, True) is None
    verify.assert_not_called()
    assert dispatch(31) == (job.RECOVERY,day)
    verify.return_value = False
    assert dispatch(31) is None


def test_late_bfo_only_special_session():
    def hours(day):
        return {"BFO": [(at(day, "18:00"), at(day, "19:00"))] if str(day) == SATURDAY else [], "NFO": []}
    assert job.latest_session(at(SATURDAY, "20:14"), hours) is None
    assert job.latest_session(at(SATURDAY, "20:15"), hours)[2] == {"SENSEX"}
    def read(group):
        assert group == "secondary"
        return {SATURDAY: {"digest": "verified", "coverage": {"SENSEX": {"missingNativeRanges": []}}}}
    assert job.decide(at(SATURDAY, "20:15"), read, Mock(side_effect=AssertionError), hours) is None


@pytest.mark.parametrize("change", [
    lambda row: row.update(digest=None),
    lambda row: row.update(missing=["SENSEX"]),
    lambda row: row["coverage"].pop("FINNIFTY"),
])
def test_partial_collector_needs_a_dated_import(change):
    def read(group):
        rows = receipt(group)
        if group == "secondary":
            change(rows[FRIDAY])
        return rows
    assert job.decide(at(SATURDAY, "07:00"), read, lambda w: [], market) == (job.ARCHIVE, FRIDAY)


def test_active_or_recent_attempt_prevents_duplicate_dispatch():
    now = at(SATURDAY, "07:00")
    for event in (run(now - timedelta(hours=3), "queued"), run(now - timedelta(hours=3), "in_progress"),
                  run(now - timedelta(minutes=12), conclusion="failure")):
        assert job.decide(now, lambda g: {}, lambda w: [event], market) is None
        assert job.decide(now, with_gap, lambda w: [event], market) is None
        assert job.decide(now, with_gap, lambda w: [] if w == job.ARCHIVE else [event], market) is None


def test_saved_archive_with_native_gaps_only_catches_up_recovery():
    now = at(SATURDAY, "07:15")
    history = {job.ARCHIVE: [run(at(FRIDAY, "17:22"), conclusion="failure")], job.RECOVERY: []}
    receipts = set()
    def check(when):
        return job.decide(when, with_gap, history.__getitem__, market, lambda name, runs: name in receipts)
    assert check(at(FRIDAY, "17:30")) is None
    assert check(at(FRIDAY, "18:00")) == (job.RECOVERY, FRIDAY)
    history[job.RECOVERY] = [run(at(FRIDAY, "18:05"))]
    # A successful but capped pass must resume once its throttle window has expired.
    assert check(at(FRIDAY, "18:09")) is None
    assert check(at(FRIDAY, "18:11")) == (job.RECOVERY, FRIDAY)
    receipts.add(job.pass_name(FRIDAY, {"NIFTY": "verified"}, False))
    assert check(at(FRIDAY, "21:00")) is None
    assert check(at(SATURDAY, "02:59")) is None
    assert check(at(SATURDAY, "07:14")) is None
    assert check(now) == (job.RECOVERY, FRIDAY)
    history[job.RECOVERY].insert(0, run(at(SATURDAY, "03:01")))
    receipts.add(job.pass_name(FRIDAY, {"NIFTY": "verified"}, True))
    assert check(now) is None
    assert job.decide(now, receipt, Mock(side_effect=AssertionError), market) is None


def test_overnight_gate_without_receipt_and_historical_cooldown():
    runs = []
    def check(hm):
        return job.decide(at(SATURDAY, hm), with_gap, lambda name: runs if name == job.RECOVERY else [],
                          market, lambda *args: False)
    for hm in ("00:11", "03:41", "06:26", "07:14", "08:30", "09:15", "15:45"):
        assert check(hm) is None
    assert check("07:15") == (job.RECOVERY, FRIDAY)
    runs.append(run(at(SATURDAY, "07:16")))
    assert check("07:41") is None
    assert check("07:47") == (job.RECOVERY, FRIDAY)
    assert check("16:30") == (job.RECOVERY, FRIDAY)
    assert job.decide(at(SATURDAY, "00:11"), lambda g: {}, lambda w: [], market) == (job.ARCHIVE, FRIDAY)


def test_dispatch_is_pinned_to_master_and_scoped_to_the_session(monkeypatch):
    dispatch = Mock()
    monkeypatch.setattr(job, "api", Mock(return_value={"state": "active"}))
    monkeypatch.setattr(job.subprocess, "run", dispatch)
    monkeypatch.setattr(job, "decide", lambda *args: (job.ARCHIVE, FRIDAY))
    job.main()
    dispatch.assert_called_once_with(
        ["gh", "workflow", "run", job.ARCHIVE, "--ref", "master", "-f", f"day={FRIDAY}"],
        check=True, timeout=40,
    )


@pytest.mark.parametrize("workflow", [job.ARCHIVE, job.RECOVERY])
def test_archive_catchup_respects_manual_pause(monkeypatch, workflow):
    dispatch = Mock()
    monkeypatch.setattr(job.subprocess, "run", dispatch)
    monkeypatch.setattr(job, "decide", lambda *args: (workflow, FRIDAY))
    monkeypatch.setattr(job, "api", Mock(return_value={"state": "disabled_manually"}))
    job.main()
    dispatch.assert_not_called()

def test_only_unexpired_receipts_from_trusted_recovery_runs_count(monkeypatch):
    artifacts = [{"workflow_run": {"id": 2}, "expired": False}, {"workflow_run": {"id": 1}, "expired": True}]
    api = Mock(return_value={"artifacts": artifacts})
    monkeypatch.setattr(job, "api", api)
    trusted = [{"id": 1, "status": "completed", "conclusion": "failure"}]
    assert not job.has_receipt("checked", trusted)
    api.assert_called_once_with("actions/artifacts?name=checked")
    artifacts[1]["expired"] = False
    assert not job.has_receipt("checked", trusted)
    trusted[0]["conclusion"] = "success"
    assert job.has_receipt("checked", trusted)
    assert job.receipt_run("checked", trusted) == 1
    assert job.pass_name(FRIDAY, {"NIFTY": "first"}, True) != job.pass_name(FRIDAY, {"NIFTY": "replacement"}, True)
