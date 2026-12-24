"""Prove a one-day Upstox handover gap cannot turn stale prices into today's close."""
from datetime import date, datetime
import json

import pandas as pd
import pytest

from scripts import daily_candle_history as history
from scripts import publish_index_research as secondary
from scripts import refresh_forecasts as refresh
from scripts import retain_published_forecasts as retention
from volatility_lab.core.vol_lib import validate_ohlc
from volatility_lab.storage.references import text_digest

THROUGH = date(2026, 11, 19)
NOW = datetime.fromisoformat("2026-11-20T01:00:00+05:30")
COLUMNS = ["Date", "Open", "High", "Low", "Close"]


def candle(day):
    return [day + "T00:00:00+05:30", 100.0, 102.0, 98.0, 101.0, 0]


def prices():
    return pd.DataFrame([[str(d), *candle(str(d))[1:5]]
                         for d in refresh.sessions("2023-01-01", THROUGH)[-755:]], columns=COLUMNS)


def digest(df):
    return text_digest(df.to_csv(index=False, lineterminator="\n").encode())


def test_restore_one_completed_day_for_both_histories_once(tmp_path, monkeypatch):
    seed = tmp_path / "volatility_lab/data"
    seed.mkdir(parents=True)
    df = prices()
    for name in history.NAMES:
        df.iloc[:-2].to_csv(seed/name, index=False)
    monkeypatch.setattr(refresh, "ROOT", tmp_path)
    calls = []

    def fetch(url, params):
        calls.append(url)
        return {"status": "success", "data": {"candles": [] if "intraday" in url else [candle("2026-11-18")]}}

    monkeypatch.setattr(refresh, "fetch", fetch)
    monkeypatch.setattr(refresh, "fetch_json", lambda name, limit: calls.append(name))
    forecasts = {s: {"closing_risk": {"close": 101.0}} for s in refresh.KEYS}
    hashes = {n: digest(df) for n in history.NAMES}
    monkeypatch.setattr(retention, "forecast_fields", lambda *_: ((THROUGH, NOW), forecasts, {}, hashes))
    bundle = {"schema": 1, "provider": "Upstox daily candles", "through": str(THROUGH),
              "files": {n: {"csv": df.to_csv(index=False), "sha256": digest(df)} for n in history.NAMES}}
    monkeypatch.setattr(history, "fetch_bundle", lambda: history.validate(bundle))
    refresh.refresh_daily_candles(tmp_path, THROUGH, NOW, True)
    assert calls.count("live_state.json") == 1 and len(calls) == 5
    for name in history.NAMES:
        assert text_digest((tmp_path/name).read_bytes()) == hashes[name]
    with pytest.raises(ValueError, match="No verified publication"):
        refresh.published_closes(date(2026, 11, 20), NOW)
    hashes[history.NAMES[0]] = "f" * 64
    with pytest.raises(ValueError, match="differs"):
        refresh.published_closes(THROUGH, NOW)


def test_no_substitution_when_complete_or_missing_an_interior_date():
    df = prices()
    def forbidden(*_):
        pytest.fail("No access to the saved bar expected")
    complete = refresh.merge_candles(df.iloc[:-1], [candle(str(THROUGH))], THROUGH, previous=forbidden)
    assert len(complete) == len(df)
    with pytest.raises(ValueError, match="2026-11-18"):
        refresh.merge_candles(df.iloc[:-2], [candle(str(THROUGH))], THROUGH, previous=forbidden)


@pytest.mark.parametrize("problem", ["date", "conflict", "ohlc", "earlier", "digest", "duplicate", "short"])
def test_reject_invalid_or_conflicting_handover(problem):
    df = prices()
    signed = digest(df.tail(751))
    row = list(next(df.tail(1).itertuples(index=False, name=None)))
    frame = validate_ohlc(df.iloc[:-1])
    if problem == "date":
        row[0] = "2026-11-18"
    if problem == "conflict":
        frame.iloc[-1, -1] = 100.5
    if problem == "ohlc":
        row[-1] = 500
    if problem == "earlier":
        frame = frame.drop(frame.index[-4])
    if problem == "digest":
        signed = "0"*64
    if problem == "duplicate":
        frame = validate_ohlc(df)
    if problem == "short":
        frame = frame.tail(749)
    with pytest.raises(ValueError):
        refresh.restore_completed_close(frame, "SENSEX", THROUGH, row, signed)


@pytest.mark.parametrize("symbol", sorted(secondary.KEYS))
def test_secondary_verified_latest_only_no_extra_requests(monkeypatch, symbol):
    df = prices()
    bars = [candle(d) for d in df.Date.iloc[:-1]]
    calls = []
    def fetch(url, params):
        calls.append(url)
        return {"status": "success", "data": {"candles": [] if "intraday" in url else list(bars)}}
    monkeypatch.setattr(secondary, "fetch", fetch)
    row = list(next(df.tail(1).itertuples(index=False, name=None)))
    actual = secondary.daily_frame(symbol, THROUGH, None, saved=row, digest=digest(df.tail(751)))
    assert len(calls) == 2
    pd.testing.assert_frame_equal(actual, df)
    with pytest.raises(ValueError, match="Incomplete"):
        secondary.daily_frame(symbol, THROUGH, None)


def test_secondary_checkpoint_does_not_publish_prices(tmp_path, monkeypatch):
    output, checkpoint = tmp_path/"public.json", tmp_path/"private.json"
    closes = {"SENSEX": [str(THROUGH), 100.0, 102.0, 98.0, 101.0]}
    monkeypatch.setattr(secondary, "daily_chart_history", lambda *_: {})
    base = {"indices": {}, "marks": {}, "forecast_closes": {"unexpected": 1}}
    secondary.write_research(output, checkpoint, base, {}, closes)
    assert "forecast_closes" not in json.loads(output.read_bytes())
    assert json.loads(checkpoint.read_bytes())["forecast_closes"] == closes


def test_secondary_full_build_reuses_each_matching_bar_and_preserves_marks(tmp_path, monkeypatch, capsys):
    from scripts import primary_publication
    output, checkpoint = tmp_path/"index-research.json", tmp_path/"saved.json"
    base = {"schema": 1, "marks": {}, "indices": {}, "published_at": "2026-11-18"}
    output.write_text(json.dumps(base))
    df = prices()
    bars = {symbol: [candle(day) for day in df.Date] for symbol in secondary.KEYS}
    for offset, rows in enumerate(bars.values()):
        rows[-1][4] -= offset * 0.5

    def fetch(url, params):
        sym = next(s for s, key in secondary.KEYS.items() if secondary.quote(key, safe="") in url)
        return {"status": "success", "data": {"candles": [] if "intraday" in url else list(bars[sym])}}

    expiry = "2026-11-24"
    def model(catalog, data, now):
        return {"forecasts": {s: {"training_through": str(THROUGH), "expiries": []} for s in catalog}}

    monkeypatch.setattr(secondary, "completed_session", lambda now: THROUGH)
    monkeypatch.setattr(secondary, "require_sourced", lambda day: None)
    monkeypatch.setattr(secondary, "fetch_json", lambda *_: base)
    monkeypatch.setattr(secondary, "fetch", fetch)
    monkeypatch.setattr(secondary, "exchange_listings", lambda *_: {s: {expiry: {}} for s in secondary.KEYS})
    monkeypatch.setattr(secondary, "dividend", lambda *_: {"as_of": str(THROUGH)})
    monkeypatch.setattr(secondary, "refresh_marks", lambda *_: None)
    monkeypatch.setattr(primary_publication, "secondary", lambda *_: None)
    monkeypatch.setattr(secondary, "daily_chart_history", lambda *_: {})
    monkeypatch.setattr(secondary, "build_catalog", model)
    monkeypatch.setattr(secondary, "verify_forecast_availability", lambda *_a, **_kw: None)
    secondary.build(output, checkpoint=checkpoint)
    first = json.loads(checkpoint.read_bytes())["forecast_closes"]
    assert {s: r[-1] for s, r in first.items()} == {s: rows[-1][4] for s, rows in bars.items()}
    for rows in bars.values():
        rows.pop()
    secondary.build(output, checkpoint=checkpoint)
    assert "forecast_closes" not in json.loads(output.read_bytes())
    assert json.loads(checkpoint.read_bytes())["forecast_closes"] == first
    log = capsys.readouterr().out
    assert "research refresh:" not in log and log.count("verified the saved Upstox close") == 3
