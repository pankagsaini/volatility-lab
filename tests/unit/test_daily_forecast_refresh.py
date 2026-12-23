"""Daily publication must advance past old IV snapshots without using partial candles."""
from datetime import date, datetime, timedelta
import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from scripts import refresh_forecasts as refresh, publish_live_state as publisher


def test_completed_session_respects_close_buffer_weekends_and_special_days():
    assert refresh.completed_session(datetime.fromisoformat('2026-11-13T16:29:00+05:30')) == date(2026, 11, 12)
    assert refresh.completed_session(datetime.fromisoformat('2026-11-13T16:30:00+05:30')) == date(2026, 11, 13)
    assert refresh.completed_session(datetime.fromisoformat('2026-11-15T18:00:00+05:30')) == date(2026, 11, 13)
    assert refresh.completed_session(datetime.fromisoformat('2026-11-08T17:00:00+05:30')) == date(2026, 11, 8)
    with pytest.raises(ValueError, match='timezone'):
        refresh.completed_session(datetime(2026, 11, 13))


def test_daily_merge_requires_all_completed_sessions_and_ignores_future():
    frame = pd.DataFrame([['2026-11-11', 100, 102, 99, 101]], columns=['Date','Open','High','Low','Close'])
    candles = [[f'2026-11-{day}T00:00:00+05:30', 100, 102, 99, 101, 0] for day in [12,13,16]]
    result = refresh.merge_candles(frame, candles, date(2026, 11, 13))
    assert list(result.Date.dt.day) == [11,12,13]
    with pytest.raises(ValueError, match='missing a completed session'):
        refresh.merge_candles(frame, candles[1:], date(2026, 11, 13))


def test_publisher_uses_new_close_even_when_iv_snapshot_is_older(monkeypatch):
    data = Path(__file__).parents[2] / 'volatility_lab/data'
    catalog = {'NIFTY': [
        {'expiry': day, 'ivCapturedAt': '2026-11-13T13:14:00+05:30'}
        for day in ('2026-11-17', '2026-12-15')
    ]}
    received = []

    def model(history):
        received.append(history.index.max().date().isoformat())
        return np.full(265, 0.14 ** 2 / 245), 'Ready', 750

    monkeypatch.setattr('volatility_lab.forecasting.egarch.fit_egarch', model)
    state = publisher.build('var marketCatalog = ' + json.dumps(catalog) + ';', data,
                            as_of=datetime.fromisoformat('2026-11-15T18:00:00+05:30'))
    assert received == ['2026-11-13']
    series = state['forecasts']['NIFTY']
    assert series['training_through'] == '2026-11-13'
    assert [row['egarch'] for row in series['expiries']] == [14, 14]
    assert series['expiries'][0]['sessions'] < series['expiries'][1]['sessions']
    assert 'ewma' not in series['expiries'][0]


def test_missing_session_inside_preexisting_training_history_is_rejected():
    frame = pd.DataFrame([[day, 100, 102, 99, 101] for day in ('2026-11-11', '2026-11-13')],
                         columns=['Date', 'Open', 'High', 'Low', 'Close'])
    final = [['2026-11-16T00:00:00+05:30', 100, 102, 99, 101, 0]]
    with pytest.raises(ValueError, match='missing a completed session'):
        refresh.merge_candles(frame, final, date(2026, 11, 16))


def test_live_catalogue_supersedes_static_and_rejects_missing_index(monkeypatch):
    html = 'var marketCatalog = {"NIFTY":[{"expiry":"2026-12-14"}],"BANKNIFTY":[]};'
    monkeypatch.setattr(publisher, 'build_catalog', lambda catalog, data, as_of: catalog)
    actual = {'NIFTY': {'option_expiries': ['2026-12-15']}, 'BANKNIFTY': {'option_expiries': ['2026-12-29']}}
    assert publisher.build(html, None, catalogue=actual)['NIFTY'] == [{'expiry': '2026-12-15'}]
    del actual['BANKNIFTY']
    with pytest.raises(ValueError, match='BANKNIFTY'):
        publisher.build(html, None, catalogue=actual)


def test_current_risk_can_publish_when_all_listed_expiries_await_calendar(monkeypatch):
    # Reproduce the pre-circular environment of this November capture.
    from volatility_lab.forecasting import expiry_forecast
    monkeypatch.setattr(expiry_forecast, 'LAST_SOURCED_HOLIDAY_YEAR', 2026)
    monkeypatch.setattr(publisher, 'LAST_SOURCED_HOLIDAY_YEAR', 2026)
    data = Path(__file__).parents[2] / 'volatility_lab/data'
    as_of = datetime.fromisoformat('2026-11-17T17:00:00+05:30')
    catalog = {'BANKNIFTY': [{'expiry': '2027-01-25'}]}
    series = publisher.build_catalog(catalog, data, as_of)['forecasts']['BANKNIFTY']
    assert series['closing_risk']['as_of'] == '2026-11-17'
    point = series['expiries'][0]
    assert point['estimated_egarch'] > 0 and point['estimated_sessions'] > 0
    assert point['calendar_status'] == 'Estimated weekday horizon'
    publisher.verify_forecast_availability([point], require_estimates=True)
    with pytest.raises(ValueError, match='estimated EGARCH horizon'):
        publisher.verify_forecast_availability([dict(point, estimated_sessions=1)], require_estimates=True)
    assert 'egarch' not in series['expiries'][0]
    publisher.verify_forecast_availability(series['expiries'])
    with pytest.raises(ValueError, match='No eligible EGARCH'):
        publisher.verify_forecast_availability([{'expiry': '2026-12-29', 'egarch': None}, *series['expiries']])


@pytest.mark.parametrize('bad', [None, 0, -1, float('nan'), float('inf'), True, '14'])
def test_one_ready_expiry_cannot_hide_another_missing_forecast(bad):
    ready = {'expiry': '2026-12-08', 'egarch': 12.6, 'status': 'Ready'}
    with pytest.raises(ValueError, match='2026-12-15'):
        publisher.verify_forecast_availability([ready, {'expiry': '2026-12-15', 'egarch': bad}])
    publisher.verify_forecast_availability([ready, {'expiry': '2028-01-04'}])


def test_reject_duplicate_unverified_and_failed_model_points():
    ready = {'expiry': '2026-12-08', 'egarch': 12.6}
    publisher.verify_forecast_availability([dict(ready, status='PerformanceWarning')])
    for extra in (ready, dict(ready, expiry='2028-01-04'), dict(ready, expiry='2026-12-15', status='Failed')):
        with pytest.raises(ValueError):
            publisher.verify_forecast_availability([ready, extra])


def test_snapshot_risk_uses_prior_dated_closes_only():
    from volatility_lab.ingestion.snapshot_risk import prior_close_metrics
    import math
    from statistics import stdev

    dates = pd.date_range('2026-10-01', periods=40)
    frame = pd.DataFrame({'Date': dates.strftime('%Y-%m-%d'), 'Close': [100 + i for i in range(40)]})
    session = dates[-1].date()
    metrics = prior_close_metrics(frame, session)
    returns = [math.log((100 + i) / (99 + i)) for i in range(9, 39)]
    assert metrics['as_of'] == str(dates[-2].date())
    assert metrics['hv30'] == pytest.approx(stdev(returns) * 100 * math.sqrt(245))
    frame.loc[39, 'Close'] = 9999
    assert prior_close_metrics(frame, session) == metrics
    assert prior_close_metrics(frame.iloc[:10], session) == {}


@pytest.mark.parametrize('now', ['2026-11-25T17:30:00+05:30', '2026-11-26T01:15:00+05:30'])
def test_daily_refresh_uses_only_the_completed_broker_candle(tmp_path, monkeypatch, now):
    data_dir = Path(__file__).parents[2] / 'volatility_lab/data'
    latest = pd.read_csv(data_dir / 'nifty_one_year.csv').Date.max()
    expected = date(2026, 11, 25)
    prior_sessions = refresh.sessions(pd.Timestamp(latest).date() + timedelta(days=1), expected)
    assert prior_sessions[-1] == expected

    as_of = datetime.fromisoformat(now)
    close_date = '2026-11-25'
    calls = []

    def fake_fetch(url, params):
        calls.append(url)
        if '/intraday/' in url:
            return {'status': 'success', 'data': {'candles': [[f'{close_date}T00:00:00+05:30', 100, 102, 99, 101, 0]]}}
        candles = [[f'{day.isoformat()}T00:00:00+05:30', 100, 102, 99, 101, 0] for day in prior_sessions[:-1]]
        return {'status': 'success', 'data': {'candles': candles}}

    monkeypatch.setattr(refresh, 'fetch', fake_fetch)
    refresh.refresh_daily_candles(tmp_path, expected, as_of)
    assert sum('/intraday/' in url for url in calls) == 2
    assert pd.read_csv(tmp_path / 'nifty_one_year.csv').Date.iloc[-1] == '2026-11-25'

    close_date = '2026-11-26'
    with pytest.raises(ValueError, match='missing a completed session'):
        refresh.refresh_daily_candles(tmp_path, expected, as_of)

    with pytest.raises(ValueError, match='unfinished'):
        refresh.refresh_daily_candles(tmp_path, expected, datetime.fromisoformat('2026-11-25T11:00:00+05:30'))

    monkeypatch.setattr(refresh, 'fetch', lambda url, params: {'status': 'success', 'data': {'candles': []}} if '/intraday/' in url else fake_fetch(url, params))
    with pytest.raises(ValueError, match='missing a completed session'):
        refresh.refresh_daily_candles(tmp_path, expected, as_of)


def test_bulk_closing_history_matches_each_prior_close_across_calendar_gaps():
    from volatility_lab.ingestion.snapshot_risk import closing_risk_history, prior_close_metrics

    days = pd.bdate_range('2025-01-01', periods=210).delete(slice(80, 145))
    candles = pd.DataFrame({'Date': days.strftime('%Y-%m-%d'), 'Close': [102 + (i % 17) for i in range(len(days))]})
    start, through = candles.Date.iloc[19], candles.Date.iloc[-8]
    expected = {}
    for day in candles.Date:
        if start <= day <= through:
            metrics = prior_close_metrics(candles, date.fromisoformat(day) + timedelta(days=1))
            if metrics:
                expected[day] = metrics
    assert dict(closing_risk_history(candles, start, through)) == expected


def test_snapshot_is_written_while_candles_are_still_pending(tmp_path, monkeypatch):
    from threading import Event

    (tmp_path / 'docs').mkdir()
    (tmp_path / 'docs/index.html').touch()
    config = tmp_path / 'volatility_lab/cloud/apps_script/sync_config.json'
    config.parent.mkdir(parents=True)
    config.write_text('{"web_app_url":"https://example.invalid"}')
    monkeypatch.setattr(refresh, 'ROOT', tmp_path)
    saved = Event()

    def delayed_candles(*args):
        assert saved.wait(timeout=5)
        raise ValueError('Missing completed candle')

    def write_snapshot(snapshot, path, now):
        path.write_text(json.dumps(snapshot))
        saved.set()

    monkeypatch.setattr(refresh, 'fetch', lambda *args: {'id': 1})
    monkeypatch.setattr(refresh, 'write_public_snapshot', write_snapshot)
    monkeypatch.setattr(refresh, 'refresh_daily_candles', delayed_candles)
    with pytest.raises(ValueError, match='Missing completed candle'):
        refresh.refresh(now=datetime.fromisoformat('2026-11-25T17:00:00+05:30'))
    assert json.loads((tmp_path / 'docs/latest-snapshot.json').read_bytes()) == {'id': 1}


def test_snapshot_requires_all_listed_active_chains_and_preserves_last_release(tmp_path):
    day, front, later = "2026-12-11", "2026-12-15", "2027-01-25"
    path = tmp_path / "latest-snapshot.json"
    now = datetime.fromisoformat(day + "T15:45:12+05:30")
    stamp = now.isoformat()
    indices = {symbol: {"option_expiries": [later], "futures": []} for symbol in refresh.KEYS}
    records = [{"label": "quotes", "retrieved_at": stamp, "data": {}}]
    for symbol, token in refresh.KEYS.items():
        records.append({"label": f"{symbol}|{later}", "retrieved_at": stamp, "chain_retrieved_at": stamp,
                        "data": [{"expiry": later, "underlying_key": token, "strike_price": 100,
                                  "underlying_spot_price": 100}]})
    snapshot = {"provider": "Upstox", "schema": 1, "mode": "snapshot", "status": "complete",
                "day": day, "retrieved_at": stamp, "nfo_session_validated": True, "records": records,
                "catalogue": {"day": day, "indices": indices}}
    # An expiring contract stops at 15:30. The future-year listing remains required.
    indices["NIFTY"]["option_expiries"].insert(0, day)
    refresh.write_public_snapshot(snapshot, path, now)
    old = path.read_bytes()
    indices["NIFTY"]["option_expiries"].insert(1, front)
    with pytest.raises(ValueError, match="Incomplete NIFTY expiry membership"):
        refresh.write_public_snapshot(snapshot, path, now)
    assert path.read_bytes() == old
    indices["NIFTY"]["option_expiries"] = [later]
    records[1]["chain_retrieved_at"] = (now + timedelta(seconds=1)).isoformat()
    with pytest.raises(ValueError, match="chain time"):
        refresh.write_public_snapshot(snapshot, path, now)
    assert path.read_bytes() == old


def test_close_and_holiday_revision_recheck_all_retained_rows(monkeypatch):
    row = dict(expiry="2026-12-29", training_through="2026-12-24", as_of="2026-12-24T15:45:00+05:30",
               egarch=14, sessions=2)
    publisher.verify_forecast_availability([row], require_estimates=True)
    for bad in (dict(row, sessions=3), dict(row, as_of="2026-12-24T15:44:59+05:30"),
                dict(row, calendar_status=publisher.ESTIMATED_CALENDAR, estimated_egarch=13)):
        with pytest.raises(ValueError):
            publisher.verify_forecast_availability([bad], require_estimates=True)
        publisher.withhold_provisional_forecasts([bad])
        assert {"egarch", "sessions", "estimated_egarch"}.isdisjoint(bad)
    prior = publisher.is_trading_day
    monkeypatch.setattr(publisher, "is_trading_day", lambda d, **kw: d.day != 28 and prior(d, **kw))
    publisher.withhold_provisional_forecasts([row])
    assert "egarch" not in row and "revised" in row["status"]
