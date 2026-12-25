"""Regression checks for the 17 December history pass. No provider traffic."""
from contextlib import nullcontext
from datetime import date, datetime
from hashlib import sha256
import json
from unittest.mock import Mock

import pytest

from scripts import archive_watchdog as watch, capture_health_issue as issue, continuity, update_session_archive as archive


DAY = "2026-12-17"
NEXT = "2026-12-18"


def at(clock, day=NEXT):
    return datetime.fromisoformat(f"{day}T{clock}:00+05:30")


def hours(day):
    periods = [(at("09:15", day), at("15:45", day))] if str(day) in (DAY, NEXT) else []
    return {"NFO": periods, "BFO": periods}


def inventories():
    def entry(group, day):
        return {"files": 333, "digest": day + group, "coverage": {
            sym: {"missingNativeRanges": ["10:42"] if day == DAY else []} for sym in watch.GROUPS[group]}}
    return {g: {d: entry(g, d) for d in (DAY, NEXT)} for g in watch.GROUPS}


def prove(rows, day=DAY):
    for group, entries in rows.items():
        entries[day]["recoveryProof"] = {s: {"periods": [["09:15", "15:30"]], "grid": "a"*64}
                                        for s in watch.GROUPS[group]}


def test_last_verified_session_is_carried_across_holiday_and_weekend():
    source, next_day = "2026-12-24", "2026-12-28"
    rows = inventories()
    for records in rows.values():
        records[source] = records.pop(DAY)
        records[next_day] = records.pop(NEXT)
        for day in ("25", "26", "27"):
            records["2026-12-"+day] = {"exchangeClosed": True}
    prove(rows, source)
    prior, today = at("15:45", source), at("15:45", next_day)
    gaps = {}
    continuity.include_previous(gaps, rows, {"NFO": prior}, today.date())
    assert not gaps
    continuity.include_previous(gaps, rows, {"NFO": today}, today.date())
    assert gaps == {source: {sym: DAY+group for group, syms in watch.GROUPS.items() for sym in syms}}


@pytest.mark.parametrize("change", ["exact","previous","failed","progress","expired","unknown","different","no_proof"])
def test_exhausted_incident_requires_the_same_day_and_inventory(tmp_path, monkeypatch, change):
    rows = inventories()
    prove(rows)
    history = [dict(completed(), id=12), dict(completed(), id=13, conclusion="failure")]
    marker = watch.pass_name(DAY, continuity.history_sources(rows, DAY), True)
    if change == "different":
        rows["primary"][DAY]["digest"] = "new inventory"
    if change == "no_proof":
        del rows["primary"][DAY]["recoveryProof"]
    receipt = dict(name=marker, expired=change=="expired",
                   workflow_run=dict(id={"failed":13,"unknown":999}.get(change,12)))
    if change == "progress":
        receipt["name"] += "-progress"
    report = tmp_path/"continuity.json"
    report.write_text("[]")
    report.with_suffix(".candles.json").write_text(json.dumps(continuity.candle_handoff(rows, history)))
    prior_id = 14 if change == "previous" else 11
    body = ("<!-- volatility-lab-continuity -->\n\n- "+DAY+" historical recovery incomplete (NIFTY). "
            f"[See evidence](https://github.com/owner/repo/actions/runs/{prior_id}).")
    current = dict(number=1, state="open", body=body, assignees=[dict(login="owner")])
    monkeypatch.setenv("GITHUB_REPOSITORY","owner/repo")
    monkeypatch.setenv("CHECK_OUTCOME", "success")

    def api(method, path, data=None, **kwargs):
        if method == "GET" and "/actions/artifacts" in path:
            return {"artifacts": [receipt] if path.endswith("="+receipt["name"]) else []}
        if method == "GET":
            return [[current]]
        assert method == "PATCH"
        current.update(data)
        current["assignees"] = [dict(login="owner")]
        return current

    assert issue.main(["--continuity", "--report", str(report)], api=api) == 0
    assert (current["state"] == "closed") == (change == "exact")
    if change != "exact":
        assert DAY+" historical recovery incomplete" in current["body"]


def completed(clock="07:46"):
    return dict(id=1, status="completed", conclusion="success", updated_at=at(clock).isoformat())


def decide(rows, when, recovery=None, archives=None, checked=(), calendar=hours):
    runs = {watch.ARCHIVE: archives or [], watch.RECOVERY: recovery if recovery is not None else [completed()]}
    return watch.decide(at(when), rows.__getitem__, runs.__getitem__, calendar, lambda name, _: name in checked)


@pytest.mark.parametrize("clock,ok,expired,capped", [
    ("16:29", True, False, False), ("17:00", True, False, False),
    ("17:01", True, False, True), ("18:59", False, False, False),
    ("18:59", True, True, False), ("19:01", True, False, False)])
def test_evening_capped_receipt_is_visible_without_certifying(monkeypatch, clock, ok, expired, capped):
    rows = inventories()
    prove(rows)
    sources = {s:DAY+g for g,syms in watch.GROUPS.items() for s in syms}
    name = watch.pass_name(DAY, sources, True) + "-progress"
    artifact = {"expired":expired,"workflow_run":{"id":1}}
    monkeypatch.setattr(watch, "api", lambda path: {"artifacts":[artifact] if path.endswith("="+name) else []})
    run = dict(completed(clock), conclusion="success" if ok else "failure")
    alert, = continuity.historical_status(DAY, sources, at("19:00"), rows, [run])
    assert ("capped" in alert) == capped
    assert ("overdue" in alert) != capped
    changed, = continuity.historical_status(DAY, dict(sources, NIFTY="different"), at("19:00"), rows, [run])
    assert "overdue" in changed


def test_old_receipt_cannot_certify_new_contract_checks():
    old = sha256(json.dumps(["quote-evidence-v2", [], {}, {}], sort_keys=True).encode()).hexdigest()
    assert archive.receipt_digest([], {}, "2026-12-16", {}) == old
    new = archive.receipt_digest([], {}, DAY, {})
    assert new != old
    assert watch.pass_name(DAY, {"NIFTY":new}, True) != watch.pass_name(DAY, {"NIFTY":old}, True)
    rows = inventories()
    primary = rows["primary"][DAY]
    assert watch.needs_proof(date.fromisoformat(DAY), primary)
    prove(rows)
    primary["recoveryProof"]["NIFTY"]["grid"] = None
    assert not watch.needs_proof(date.fromisoformat(DAY), primary)
    del primary["recoveryProof"]["BANKNIFTY"]["periods"]
    assert watch.needs_proof(date.fromisoformat(DAY), primary)


def test_rollover_repairs_inventory_before_history_and_preserves_market_pause():
    rows = inventories()
    for when in ("09:15", "12:45", "16:29", "16:47", "17:14"):
        assert decide(rows, when) is None
    assert decide(rows, "17:15") == (watch.ARCHIVE, DAY)
    assert decide(rows, "17:15", archives=[completed("16:47")]) is None
    prove(rows)
    assert decide(rows, "17:15") == (watch.RECOVERY, DAY)
    assert decide(rows, "17:15", recovery=[completed("17:00")]) is None
    assert decide(rows, "17:15", recovery=[dict(completed(), status="queued")]) is None
    assert decide(rows, "17:15", recovery=[dict(completed("16:31"),conclusion="failure")]) is None
    assert decide(rows, "17:15", archives=[dict(completed(),status="in_progress")]) is None


def test_matching_inventory_gets_proof_once_after_close(tmp_path, monkeypatch):
    day = date.fromisoformat(DAY)
    listing = [{"name": "source", "size": 100, "md5Checksum": "same"}]
    symbols = watch.GROUPS["primary"]
    periods = hours(day)["NFO"]
    closes = {s: [(DAY, 100)] for s in symbols}
    signature = archive.receipt_digest(listing, closes, DAY, dict.fromkeys(symbols, periods))
    counts = dict(expectedMinutes=391, nativeMinutes=390, bookMinutes=390, bookAtClose=True,
                  nativePoints=390, atmTradePairs=390, atmBookPairs=390, atmTradePairsAt0922=1,
                  missingNativeRanges=["10:42"], missingBookRanges=["10:42"])
    coverage = dict.fromkeys(symbols, counts)
    path = tmp_path / "primary-imports.json"
    archive.save(path, {DAY: dict(files=1, digest=signature, coverageVersion=archive.COVERAGE_VERSION,
                                 missing=[], pendingDailyClose=[], coverage=coverage)})
    before = path.read_bytes()
    reader = Mock()
    reader.inventory.return_value = {DAY: listing}
    monkeypatch.setattr(archive, "session_sources", lambda *_: nullcontext({"primary":reader}))
    monkeypatch.setattr(archive, "exchange_windows", lambda *_: {"NFO": periods})
    monkeypatch.setattr(archive, "published_closes", lambda *_: closes)
    monkeypatch.setattr(archive, "fetch_captures", Mock())
    rows = inventories()
    prove(rows)
    proof = rows["primary"][DAY]["recoveryProof"]
    importer = Mock(return_value=dict(availableSymbols=list(symbols), writtenSymbols=[], coverage=coverage,
                                      recoveryProof=proof))
    monkeypatch.setattr(archive, "import_sessions", importer)
    def scan(when):
        errors = []
        archive.process_group("primary", tmp_path, None, None, at(when), errors, set(), day)
        assert not errors
    scan("13:15")
    assert path.read_bytes() == before and not importer.called
    scan("17:00")
    saved = json.loads(path.read_bytes())[DAY]
    assert saved["recoveryProof"] == proof and saved["coverage"] == coverage
    scan("21:00")
    assert importer.call_count == 1 and archive.fetch_captures.call_count == 1


def test_late_session_blocks_previous_history():
    def late(day):
        windows = hours(day)
        if str(day) == NEXT:
            windows["BFO"] = [(at("09:15"), at("18:15"))]
        return windows
    assert decide(inventories(), "17:20", calendar=late) is None


def test_current_session_first_and_no_duplicate_or_incomplete_loops():
    rows = inventories()
    prove(rows)
    prove(rows, NEXT)
    rows["primary"][NEXT]["coverage"]["NIFTY"]["missingNativeRanges"] = ["10:15"]
    assert decide(rows, "18:00") == (watch.RECOVERY, NEXT)
    today = watch.pass_name(NEXT, {"NIFTY":NEXT+"primary"}, False)
    prior = watch.pass_name(DAY, {s:DAY+g for g,syms in watch.GROUPS.items() for s in syms}, True)
    assert decide(rows, "18:00", checked={today}) == (watch.RECOVERY, DAY)
    for result in (prior, prior+"-incomplete"):
        assert decide(rows, "18:00", checked={today, result}) is None


def test_previous_trading_day_resumes_across_midnight_and_weekend():
    rows = inventories()
    prove(rows)
    def run(now, recent=False, finished=False):
        history = [completed()]
        if recent:
            history[0]["updated_at"] = (now - watch.timedelta(minutes=29)).isoformat()
        return watch.decide(now, rows.__getitem__, lambda w: history if w == watch.RECOVERY else [],
                            hours, lambda key, _: finished)
    for when in (at("00:50", "2026-12-19"), at("19:05", "2026-12-20")):
        assert run(when) == (watch.RECOVERY, DAY)
        assert run(when, recent=True) is None
        assert run(when, finished=True) is None
    assert run(at("09:15", "2026-12-19")) is None
    # Missing receipts never manufacture a previous session or a historic import.
    del rows["secondary"][DAY]
    assert run(at("18:05", "2026-12-19")) is None


def test_no_extra_calendar_lookup_for_an_intact_session():
    rows = inventories()
    for entries in rows.values():
        for item in entries[DAY]["coverage"].values():
            item["missingNativeRanges"] = []
    calendar = Mock(side_effect=hours)
    assert watch.decide(at("18:05"), rows.__getitem__, lambda _: [], calendar) is None
    calendar.assert_called_once_with(date.fromisoformat(NEXT))


def test_monday_uses_fridays_actual_receipt():
    rows = inventories()
    for group, entries in rows.items():
        entries["2026-12-21"] = entries.pop(NEXT)
        entries[NEXT] = entries.pop(DAY)
    prove(rows, NEXT)
    def calendar(day):
        if str(day) == "2026-12-21":
            block = [(at("09:15", day), at("15:45", day))]
            return {"BFO":block, "NFO":block}
        return hours(day)
    assert watch.decide(at("18:05", "2026-12-21"), rows.__getitem__, lambda w: [], calendar) == (watch.RECOVERY, NEXT)


@pytest.mark.parametrize("phase", ["legacy", "capped", "partial", "done", "progress"])
def test_report_keeps_pause_visible_and_requires_matching_receipt(monkeypatch, phase):
    rows = inventories()
    if phase != "legacy":
        prove(rows)
    sources = {s:DAY+g for g,syms in watch.GROUPS.items() for s in syms}
    key = watch.pass_name(DAY, sources, True)
    monkeypatch.setattr(watch, "has_receipt", lambda name, _: name == {
        "legacy":key, "capped":None, "partial":key+"-incomplete", "done":key, "progress":key+"-progress"}[phase])
    monkeypatch.setattr(watch, "receipt_run", lambda name, _: 37 if phase == "partial" and name == key+"-incomplete" else None)
    def status(clock):
        return " ".join(continuity.historical_status(DAY, sources, at(clock), rows, [completed()]))
    assert not status("07:45")
    if phase == "done":
        assert not status("12:00") and not status("18:00")
    elif phase == "progress":
        assert not status("12:00") and "overdue" in status("16:30")
        assert decide(rows, "18:00", checked={key+"-progress"}) == (watch.RECOVERY, DAY)
    elif phase == "partial":
        partial = status("12:00")
        assert "incomplete" in partial and "NIFTY" in partial
        assert "neither zero trades nor missing IV" in partial and "/actions/runs/37" in partial
    else:
        assert "Paused for live IV" in status("12:00") and "overdue" in status("18:00")
        assert ("contract" in status("12:00")) == (phase == "legacy")
