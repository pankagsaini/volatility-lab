"""A daily aggregate may inform a signal; it cannot supply a contract price."""
from datetime import date, datetime, time, timedelta
from hashlib import sha256
import json

import pytest

from scripts import surface_publication as desk
from scripts.refresh_forecasts import attach_surface_references
from volatility_lab.backtest.backtest_signals import SignalRows
from volatility_lab.backtest.strategy_backtest import simulate
from volatility_lab.core.market_calendar import IST


def mark(day, iv, *, native=False):
    at = datetime.combine(date.fromisoformat(day), time(15, 15), IST)
    return dict(date=day, symbol="NIFTY", cycle="WEEK", minute=int(at.timestamp()),
                available_at=(at + timedelta(seconds=45 if native else 60)).isoformat(), atm_iv_pct=iv,
                source="upstox_live" if native else "dhan_historical",
                calibration_id=None if native else "a" * 64, expiry="2026-11-17" if native else None)


def test_seed_validation_uses_pinned_content_and_only_allows_aggregates(tmp_path, monkeypatch):
    original = dict(mark("2026-11-11", 10), raw_chain={"private": True})
    monkeypatch.setattr(desk, "daily_surface", lambda symbol, **kw: [original] if symbol == "NIFTY" else [])
    digest = desk.export_seed(tmp_path / "private.json")
    payload = (tmp_path / "private.json").read_bytes()
    assert sha256(payload).hexdigest() == digest
    assert b"private" not in payload and b"raw_chain" not in payload

    class Reader:
        def download(self, file, path):
            path.write_bytes(payload)

    seed = desk.read_seed(Reader(), tmp_path, "test-file", digest)
    assert seed["NIFTY"][0]["atm_iv_pct"] == 10
    with pytest.raises(ValueError, match="checksum"):
        desk.read_seed(Reader(), tmp_path, "test-file", "b" * 64)
    invalid = dict(original, date="2026-11-27")
    with pytest.raises(ValueError, match="Invalid calibrated"):
        desk.seed_row("NIFTY", invalid)
    assert desk.read_seed(None, tmp_path, None, None) == {"NIFTY": [], "BANKNIFTY": []}


def test_completed_as_of_and_upstox_precedence(tmp_path):
    day = "2026-11-12"
    early = mark("2026-11-11", 12)
    private = dict(mark(day, 13), skew_2_pp=1)
    native = mark(day, 14, native=True)
    late = dict(mark("2026-11-09", 11), available_at="2026-11-16T15:30:00+05:30")
    cutoff = datetime.fromisoformat("2026-11-13T16:30:00+05:30")
    history = desk.publication({"NIFTY": [late, early, private]}, [("NIFTY", native)], tmp_path, day, cutoff)
    row = history["NIFTY"]
    assert [r[:3] for r in row["observations"]] == [
        ["2026-11-11", 12, "dhan_historical"], [day, 14, "upstox_live"]]
    stat = row["norms"]["5y"]["atm_iv_pct"]
    assert (stat["n"], stat["sources"], stat["percentile"]) == (1, {"dhan_historical": 1}, None)
    assert row["norms"]["5y"]["skew_2_pp"]["value"] is None
    late_native = dict(native, available_at="2026-11-16T15:30:00+05:30")
    fallback = desk.publication({"NIFTY": [private]}, [("NIFTY", late_native)], tmp_path, day, cutoff)
    assert fallback["NIFTY"]["source"] == "dhan_historical"

    points = [dict(expiry=exp, training_through=day, as_of=stamp, egarch=12) for exp, stamp in (
        ("2026-11-17", day+"T15:30:00+05:30"), ("2026-11-24", day+"T15:30:00+05:30"),
        ("2026-11-17", day+"T15:15:10+05:30"))]
    attach_surface_references({"forecasts": {"NIFTY": {"expiries": points}}}, history)
    assert points[0]["observed_surface"]["atm_iv_pct"] == 14
    assert all("observed_surface" not in point for point in points[1:])
    assert all(point["egarch"] == 12 for point in points)


def test_verified_and_unresolved_seed_expiries_preserve_dte_eligibility():
    row = mark("2026-11-11", 10)
    assert desk.seed_row("NIFTY", row)["expiry"] is None
    attested = dict(row, expiry="2026-11-17", expiry_source="calendar_and_traded_candles",
                    available_at="2026-11-12T00:00:00+05:30")
    assert desk.seed_row("NIFTY", attested)["expiry_source"] == "calendar_and_traded_candles"
    assert desk.seed_row("NIFTY", attested)["expiry"] == "2026-11-17"
    for invalid in (dict(attested, expiry_source=None), dict(attested, expiry="2026-11-10"),
                    dict(attested, available_at=row["available_at"]), dict(attested, expiry=None)):
        with pytest.raises(ValueError, match="expiry evidence"):
            desk.seed_row("NIFTY", invalid)


def test_archive_candidate_uses_actual_chain_time_and_single_latest_capture():
    day = "2026-11-12"
    def report(stamp, iv):
        captured = day + "T" + stamp + "+05:30"
        sides = {side: {"instrument_key": key, "option_greeks": {"iv": iv}} for side, key in
                 (("call_options", "NSE_FO|1"), ("put_options", "NSE_FO|2"))}
        return dict(day=day, retrieved_at=captured, status="complete", mode="snapshot", provider="Upstox",
                    catalogue={"day":day, "indices":{"NIFTY":{"option_expiries":["2026-11-17"],
                               "futures":[{"expiry":"2026-11-24", "instrument_key":"NSE_FO|3"}]}}},
                    records=[{"label":"NIFTY|2026-11-17","retrieved_at":captured,"data":[dict(
                        strike_price=25000, underlying_spot_price=25000, expiry="2026-11-17",
                        underlying_key="NSE_INDEX|Nifty 50", **sides)]}])
    items = {desk.Capture(f"{day}_snapshot_{start}_complete.json.gz", ""): report(end, iv)
             for start,end,iv in (("151400","15:14:20",8), ("151452","15:15:10",12),
                                  ("151505","15:15:55",13), ("151605","15:16:20",11))}
    as_of = datetime.fromisoformat(day + "T15:30:00+05:30")
    marks = list(desk.archive_surfaces(items, items.__getitem__, day, as_of))
    assert len(marks) == 1
    assert marks[0][0] == "NIFTY" and marks[0][1]["atm_iv_pct"] == 13
    before_revision = datetime.fromisoformat(day + "T15:15:20+05:30")
    marks = list(desk.archive_surfaces(items, items.__getitem__, day, before_revision))
    assert marks[0][1]["atm_iv_pct"] == 12

    # The old collector serialized its start time and measured the full fetch.
    # Two starts in adjacent minutes can both produce valid 15:15 chains.
    def legacy(start, end, iv, duration, **extra):
        return dict(report(end, iv), retrieved_at=f"{day}T{start}+05:30",
                    schema=1, fetch_seconds=duration, **extra)

    early = desk.Capture(f"{day}_snapshot_151458_complete.json.gz", "")
    late = desk.Capture(f"{day}_snapshot_151502_complete.json.gz", "")
    archived = {early: legacy("15:14:58", "15:15:01", 14, 4),
                late: legacy("15:15:02", "15:15:04", 15, 3)}
    tomorrow = datetime.fromisoformat("2026-11-13T00:00:00+05:30")
    def recovered():
        return list(desk.archive_surfaces(archived, archived.__getitem__, day, tomorrow))

    assert list(desk.archive_surfaces(archived, archived.__getitem__, day, as_of)) == []
    assert [(r["atm_iv_pct"], r["available_at"]) for _, r in recovered()] == [(15, tomorrow.isoformat())]
    archived.pop(late)
    assert recovered()[0][1]["atm_iv_pct"] == 14
    original = archived[early]
    for changes in ({"fetch_seconds": 2}, {"nfo_session_validated": True},
                    {"source": "manual_historical_download"}, {"available_at": f"{day}T15:15:01+05:30"}):
        archived[early] = dict(original, **changes)
        assert recovered() == []
    assert original["retrieved_at"] == f"{day}T15:14:58+05:30"


def test_strategy_records_prior_surface_but_requires_fixed_leg_bars():
    day = "2026-11-13"
    signal = "prior_atm_iv_pct_percentile_1y"
    history = []
    for i in range(30):
        prior = date(2026, 10, 12) + timedelta(days=i)
        if prior.weekday() < 5:
            history.append(mark(prior.isoformat(), 10 + i/10))
    rows = SignalRows([*history, mark("2026-11-12", 15, native=True)])
    settings = dict(symbol="NIFTY", start=day, end=day, entry="09:20", exit="09:21", lots=1,
                    estimate_margin=False, legs=[dict(kind="CE", side=1)], use_upstox_fees=False,
                    filters=[(signal, 0, 100)])
    contract = dict(expiry="2026-11-17", strike_price=25000, lot_size=1,
                    instrument_type="CE", instrument_key="key")
    ticks = {"NSE_INDEX|Nifty 50": {day + " 09:19":[25000,25000,25000,25000,0]},
             "key":{day + " 09:20":[50,51,49,50,1], day + " 09:21":[54,55,53,54,1]}}
    trades, skips = simulate(settings, [contract], ticks, rows)
    assert skips.empty
    leg, = json.loads(trades.iloc[0]["Legs"])
    assert (leg["expiry"], leg["strike"], leg["option_type"], leg["key"]) == ("2026-11-17",25000,"CE","key")
    assert json.loads(trades.iloc[0]["Signal evidence"])[signal]["sources"] == {"dhan_historical":22}
    del ticks["key"][day + " 09:21"]
    trades, skips = simulate(settings, [contract], ticks, rows)
    assert trades.empty and skips.iloc[0]["Status"] == "UNFILLED_EXIT"


def test_chart_entry_point_publishes_identical_json_and_html(tmp_path, monkeypatch):
    import re
    from scripts import publish_chart_history as charts
    from scripts.paper_risk_history import write_bundle

    (tmp_path / "docs").mkdir()
    archive = tmp_path / "archive"
    archive.mkdir()
    base = {"NIFTY":[{"d":"2026-11-12"}], "BANKNIFTY":[{"d":"2026-11-12"}]}
    html = ('<script type="application/json" id="deskPublicState">{}</script>\n' +
            'var REAL_HISTORICAL_1Y = ' + json.dumps(base) + ';\n')
    (tmp_path / "index.html").write_text(html, encoding="utf-8")
    (tmp_path / "docs/live_state.json").write_text('{"forecasts":{}}', encoding="utf-8")
    bundle = tmp_path / "candles.json"
    write_bundle(charts.ROOT / "volatility_lab/data", bundle)
    monkeypatch.setattr(charts, "archive_marks", lambda *args: [])
    monkeypatch.setattr(charts, "daily_surface", lambda symbol, **kw: [mark("2026-11-11", 12)] if symbol == "NIFTY" else [])
    monkeypatch.setattr(charts, "archive_surfaces", lambda *args: [("NIFTY", mark("2026-11-12", 13, native=True))])
    charts.publish(bundle, archive, tmp_path)
    deployed = (tmp_path / "docs/index.html").read_bytes()
    assert deployed == (tmp_path / "index.html").read_bytes()
    state = json.loads((tmp_path / "docs/live_state.json").read_bytes())
    embedded = re.search(rb'<script type="application/json" id="deskPublicState">(.*?)</script>', deployed)[1]
    assert json.loads(embedded) == state
    assert [r[2] for r in state["surface_history"]["NIFTY"]["observations"]] == ["dhan_historical", "upstox_live"]
    assert "BANKNIFTY" not in state["surface_history"]
