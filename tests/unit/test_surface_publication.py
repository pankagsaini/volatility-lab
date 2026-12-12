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
    next_day = "2026-11-16"
    ticks["NSE_INDEX|Nifty 50"][next_day + " 09:19"] = [25000,25000,25000,25000,0]
    ticks["key"].update({next_day + " 09:20": [50,51,49,50,1], next_day + " 09:21": [54,55,53,54,1]})
    trades, skips = simulate(dict(settings, end=next_day, filters=[]), [contract], ticks)
    assert trades.empty and day in skips.iloc[-1]["Reason"]


def test_chart_entry_point_publishes_identical_json_and_html(tmp_path, monkeypatch):
    import re
    from scripts import publish_chart_history as charts
    from scripts.daily_candle_history import write_bundle

    (tmp_path / "docs").mkdir()
    archive = tmp_path / "archive"
    archive.mkdir()
    base = {"NIFTY":[{"d":"2026-11-12"}], "BANKNIFTY":[{"d":"2026-11-12"}]}
    html = ('<script type="application/json" id="deskPublicState">{}</script>\n' +
            'var REAL_HISTORICAL_1Y = ' + json.dumps(base) + ';\n')
    (tmp_path / "docs/index.html").write_text(html, encoding="utf-8")
    (tmp_path / "docs/live_state.json").write_text('{"forecasts":{}}', encoding="utf-8")
    bundle = tmp_path / "candles.json"
    write_bundle(charts.ROOT / "volatility_lab/data", bundle)
    monkeypatch.setattr(charts, "archive_marks", lambda *args: [])
    monkeypatch.setattr(charts, "daily_surface", lambda symbol, **kw: [mark("2026-11-11", 12)] if symbol == "NIFTY" else [])
    monkeypatch.setattr(charts, "archive_surfaces", lambda *args: [("NIFTY", mark("2026-11-12", 13, native=True))])
    charts.publish(bundle, archive, tmp_path)
    deployed = (tmp_path / "docs/index.html").read_bytes()
    assert not (tmp_path / "index.html").exists()
    state = json.loads((tmp_path / "docs/live_state.json").read_bytes())
    embedded = re.search(rb'<script type="application/json" id="deskPublicState">(.*?)</script>', deployed)[1]
    assert json.loads(embedded) == state
    assert [r[2] for r in state["surface_history"]["NIFTY"]["observations"]] == ["dhan_historical", "upstox_live"]
    assert "BANKNIFTY" not in state["surface_history"]

def test_pinned_daily_seed_reaches_normal_analytics_and_signal_loader(tmp_path, monkeypatch):
    from volatility_lab.backtest.backtest_signals import load_signals
    from volatility_lab.services.option_context import load_daily_context
    from volatility_lab.storage.unified_history import daily_surface, fixed_leg_iv

    path = tmp_path / "daily.json"
    row = dict(mark("2026-11-11", 12), available_at="2026-12-01T10:30:00+05:30")
    data = {"schema": desk.SEED_SCHEMA, "rows": {"NIFTY": [row], "BANKNIFTY": []}}
    path.write_text(json.dumps(data))
    monkeypatch.delenv("VOLAB_BROKER_HISTORY_DB", raising=False)
    monkeypatch.setenv("VOLAB_IV_SURFACE_SEED", str(path))
    monkeypatch.setenv("UNIFIED_IV_SEED_SHA256", sha256(path.read_bytes()).hexdigest())
    assert load_daily_context("NIFTY", tmp_path)[0]["atm_iv_pct"] == 12
    signals = load_signals("NIFTY", path=tmp_path / "absent.sqlite")
    assert signals.surface_history[0]["available_at"] == row["available_at"]
    assert not signals.surface_history[0].get("skew_2_pp")
    assert not daily_surface("NIFTY", end="2026-11-10")
    assert not daily_surface("NIFTY", cycle="MONTH")
    assert fixed_leg_iv("NIFTY", "2026-11-17", 25000, "PE", row["minute"], as_of=row["available_at"]) is None
    monkeypatch.setenv("UNIFIED_IV_SEED_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="checksum"):
        load_daily_context("NIFTY", tmp_path)


def test_close_reconstruction_requires_same_minute_and_closed_training(tmp_path, monkeypatch):
    import pandas as pd
    from scripts import close_surface_history as close

    day, expiry = "2026-11-12", "2026-11-17"
    origin = datetime.fromisoformat(day + "T15:40:00+05:30")
    receipt = (origin + timedelta(seconds=35)).isoformat()
    later = (origin + timedelta(days=8)).isoformat()
    quote = {"instrument_token": "NSE_INDEX|Nifty 50", "timestamp": receipt}
    atm = {"expiry": expiry, "underlying_key": quote["instrument_token"], "underlying_spot_price": 25000,
           "strike_price": 25000, "call_options": {"instrument_key":"NSE_FO|1","option_greeks":{"iv":12}},
           "put_options":{"instrument_key":"NSE_FO|2","option_greeks":{"iv":16}}}
    chain = {"label": "NIFTY|"+expiry, "data": [atm], "retrieved_at": receipt}
    cap = dict(day=day, provider="Upstox", status="complete", mode="snapshot", retrieved_at=receipt,
               catalogue={"day":day, "indices":{"NIFTY":{"option_expiries":[expiry]}}},
               records=[{"label":"quotes","data":{"spot":quote},"retrieved_at":receipt}, chain])
    eligible = close.close_observation(cap, "NIFTY", origin)
    assert eligible["IV"] == 14
    # A zero-byte close may leave one usable capture in the final trading minute.
    prior_stamp = (origin - timedelta(seconds=17)).isoformat()
    prior = json.loads(json.dumps(cap).replace(receipt, prior_stamp))
    prior_file = desk.Capture(f"{day}_snapshot_153942_complete.json.gz", "prior", 100)
    empty_close = desk.Capture(f"{day}_snapshot_154042_complete.json.gz", "empty", 0)
    exact, final = {}, {}
    rows = list(desk.archive_observations([prior_file, empty_close], {prior_file:prior}.__getitem__,
                                          day, origin + timedelta(minutes=1), at_close=True,
                                          eod_marks=exact, final_minute_marks=final))
    assert not rows and not exact
    assert final["NIFTY"][day]["atm_iv_pct"] == 14
    assert datetime.fromisoformat(final["NIFTY"][day]["chain_at"]) == datetime.fromisoformat(prior_stamp)
    listing = cap["catalogue"]["indices"]["NIFTY"]["option_expiries"]
    listing.insert(0, "2026-11-13")
    assert close.close_observation(cap, "NIFTY", origin)["Expiry"] == expiry
    assert close.front_close_mark(cap, "NIFTY", origin, close.close_observation(cap, "NIFTY", origin)) is None
    near = "2026-11-13"
    cap["records"].append(dict(chain, label="NIFTY|" + near, data=[dict(atm, expiry=near)]))
    assert close.front_close_mark(cap, "NIFTY", origin, close.close_observation(cap, "NIFTY", origin))["expiry"] == near
    cap["records"].pop()
    listing.remove(expiry)
    assert close.close_observation(cap, "NIFTY", origin) is None
    listing.append(expiry)
    quote["timestamp"] = (origin - timedelta(seconds=1)).isoformat()
    assert close.close_observation(cap, "NIFTY", origin) is None
    quote["timestamp"] = receipt
    chain["chain_retrieved_at"] = day + "T15:15:35+05:30"
    assert close.close_observation(cap, "NIFTY", origin) is None
    frame = pd.DataFrame({"Date":[day, "2026-11-13"], "Close":[25000, 27000]})
    def fit(data, ex, anchor):
        assert data.Date.tolist() == [day] and ex == expiry and anchor == origin
        return {"Expiry":expiry, "As of":origin.isoformat(), "Training through":day, "Version":"test",
                "GARCH expiry RV":13.5, "EGARCH expiry RV":12.0}
    monkeypatch.setattr(close, "expiry_forecast", fit)
    monkeypatch.setattr(close, "term_structure_forecast", fit)
    out = close.reconstruct_close_history([("NIFTY", eligible)], {"NIFTY":frame}, clock=lambda:datetime.fromisoformat(later))
    released = out["NIFTY"]
    assert released["basis"] == "reconstructed_at_publication"
    assert released["norms"] == {}
    assert released["history"][0]["models"]["GARCH"]["forecast_pct"] == 13.5
    assert close.reconstruct_close_history([("NIFTY", eligible)], {"NIFTY":frame.iloc[1:]}) == {}


def test_drive_outage_reuses_pinned_aggregates_without_advancing_dates(tmp_path, monkeypatch):
    from hashlib import sha256
    from scripts import publish_chart_history as publisher
    (tmp_path / 'docs').mkdir()
    html = 'var REAL_HISTORICAL_1Y = {};\n<script type="application/json" id="deskPublicState">{}</script>'
    (tmp_path / 'docs/index.html').write_text(html)
    (tmp_path / 'docs/live_state.json').write_text('{"forecasts":{}}')
    cache = tmp_path / 'cache'
    cache.mkdir()
    old = '2026-11-30T16:01:00+05:30'
    raw = json.dumps(dict(history={'NIFTY':[], 'BANKNIFTY':[]}, surface={'NIFTY':{'through':'2026-11-30'}},
                          atm_iv_history={'NIFTY':[['2021-11-29',18.0]]}, published=old)).encode()
    (cache / 'history.json').write_bytes(raw)
    (cache / 'history.sha256').write_text(sha256(raw).hexdigest())
    def offline(*args):
        raise publisher.DriveUnavailable('404')
    monkeypatch.setattr(publisher, 'publish', offline)
    assert not publisher.publish_with_checkpoint(None, cache, root=tmp_path)
    assert json.loads((tmp_path / 'docs/live_state.json').read_bytes())['atm_iv_history'] == {'NIFTY':[['2021-11-29',18.0]]}
    state = json.loads((tmp_path / 'docs/live_state.json').read_bytes())
    assert state['surface_archive_status'] == 'retained' and state['surface_published_at'] == old
    (cache / 'history.json').write_bytes(raw + b' ')
    with pytest.raises(ValueError, match='SHA-256'):
        publisher.publish_with_checkpoint(None, cache, root=tmp_path)
    def corrupt(*args):
        raise ValueError('seed checksum mismatch')
    monkeypatch.setattr(publisher, 'publish', corrupt)
    with pytest.raises(ValueError, match='seed checksum'):
        publisher.publish_with_checkpoint(None, cache, root=tmp_path)


def test_rejected_immutable_capture_is_downloaded_once_per_validation_mode(tmp_path, monkeypatch):
    from scripts import publish_chart_history as charts

    downloads = []
    class Reader:
        def download(self, item, path):
            downloads.append(item)
            path.write_bytes(b"fixture")

    def invalid(path, historical):
        raise ValueError("Missing option chains")

    monkeypatch.setattr(charts, "read_report", invalid)
    read = charts.archive_reader(Reader(), tmp_path)
    cap = charts.Capture("2026-11-08_snapshot_151500_complete.json.gz", "first", 7, "a" * 32)
    revision = charts.Capture(cap.name, "second", 8, "b" * 32)
    for item, historical in [(cap, True), (cap, True), (cap, False), (revision, True)]:
        with pytest.raises(ValueError, match="Missing option chains"):
            read(item, historical)
    assert downloads == [cap, cap, revision]
    assert not list(tmp_path.iterdir())


def test_incremental_archive_reuses_only_unchanged_verified_days(monkeypatch):
    from dataclasses import replace
    from scripts import publish_chart_history as charts

    first, last = "2026-11-17", "2026-11-18"
    now = datetime.fromisoformat(last + "T17:00:00+05:30")
    def item(day, stamp="151500"):
        return charts.Capture(f"{day}_snapshot_{stamp}_complete.json.gz", "private-id", 40, "a" * 32)
    seen = []
    future = False
    def read(entry, historical=False):
        seen.append(entry.name)
        return dict(retrieved_at=entry.name[:10] + "T15:15:32+05:30",
                    available_at=(now + timedelta(days=1) if future else now).isoformat())
    def scan(files, read, start, through, as_of, *, marks):
        day = files[0].name[:10]
        for f in files:
            read(f, historical=True)
        point = mark(day, len(files), native=True)
        return [[day, "NIFTY", point]], [["NIFTY", point]], [], {"NIFTY":{day:point}}, {}

    monkeypatch.setattr(charts, "_observations", scan)
    cache = {}
    def run(files, at=now):
        seen.clear()
        return charts._daily_observations(files, read, first, last, at, cache)

    base = [item(first), item(last)]
    cold = run(base)
    assert len(seen) == 2
    assert "private-id" not in json.dumps(cache)
    cache = json.loads(json.dumps(cache))
    assert run(list(reversed(base))) == cold
    assert seen == [item(last).name]  # Always refresh latest, even after close.
    assert run([replace(item(first), md5="b"*32), item(last)]) == cold
    assert len(seen) == 2
    assert run(base + [item(first, "151530")])[3]["NIFTY"][first]["atm_iv_pct"] == 2
    assert len(seen) == 3
    assert run(base) == cold and len(seen) == 2  # deletion
    assert run(base, now - timedelta(minutes=1)) == cold and len(seen) == 2
    assert run([replace(item(first), md5=None), item(last)]) == cold and first not in cache
    future = True
    run(base)
    assert not cache
    future = False
    run(base)
    from volatility_lab.core import market_calendar
    monkeypatch.setattr(market_calendar, "CALENDAR_REVISION", "revised")
    assert run(base) == cold and len(seen) == 2
    with pytest.raises(charts.DriveUnavailable):
        run([])


def test_daily_archive_keeps_transport_errors_retryable(monkeypatch):
    from scripts import publish_chart_history as charts

    capture = charts.Capture("2026-11-17_snapshot_151500_complete.json.gz", "id", 40, "a"*32)
    now = datetime.fromisoformat("2026-11-18T16:00:00+05:30")
    cache, calls = {}, []
    def read(item, historical=False):
        calls.append(item)
        raise error("bad")
    def scan(files, read, *args, **kwargs):
        with pytest.raises(ValueError):
            read(files[0], historical=True)
        return [], [], [], {}, {}
    monkeypatch.setattr(charts, "_observations", scan)
    for error in (ValueError, charts.RejectedCapture, charts.RejectedCapture):
        charts._daily_observations([capture], read, "2026-11-17", "2026-11-18", now, cache)
    assert len(calls) == 2


def test_legacy_rejections_do_not_scan_the_entire_session():
    day = "2026-11-12"
    names = ["151515", "151420", "150500", "150439", "091500"]
    items = [desk.Capture(f"{day}_snapshot_{s}_complete.json.gz", "") for s in names]
    seen = []

    def bad(item):
        seen.append(item)
        raise ValueError("No verified receipt")

    assert not list(desk.archive_surfaces(items, bad, day, datetime.fromisoformat(day + "T15:30:00+05:30")))
    assert seen == items[:3]
