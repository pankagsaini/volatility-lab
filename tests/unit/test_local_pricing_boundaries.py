"""Exercise the local broker, calendar and model boundaries without live data."""
from datetime import date, datetime
import json
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from volatility_lab.backtest.broker_options import chain_from_response
from volatility_lab.core.market_calendar import IST, session_window
from volatility_lab.forecasting.expiry_forecast import sessions
from volatility_lab.forecasting.har_research import evaluate, read_rv
from volatility_lab.pricing.smile import smile_points
from volatility_lab.services import expiry_data, futures_data, futures_rolling, option_context, web_data
from volatility_lab.storage import collector_support


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return datetime(2026, 12, 15, 15, 30, 5, tzinfo=IST)


def test_expired_radar_and_live_contract_defaults(tmp_path, monkeypatch):
    monkeypatch.setattr(web_data, 'DATA', tmp_path)
    monkeypatch.setattr(web_data, 'datetime', Clock)
    row = {'Instrument': 'NIFTY', 'Price': 25000, 'IV': 14, 'IV-RV Spread': 3,
           'As of': '2026-12-15T15:29:59+05:30', 'Expiry': '2026-12-15'}
    rows = [row, dict(row, Expiry='2027-01-05'), dict(row, Expiry='2026-12-22', IV=18)]
    monkeypatch.setattr(expiry_data, 'load_snapshot', lambda *a, **kw: {'rows': rows})
    monkeypatch.setattr(option_context, 'load_daily_context', lambda *a, **kw: [])
    monkeypatch.setattr(option_context, 'recorded_forecast_context', lambda *a, **kw: {})
    assert web_data.get_trade_radar('NIFTY', row['Expiry'])['bias_action'] == 'Withheld'
    assert web_data.get_trade_radar('NIFTY')['expiry'] == '2026-12-22'
    assert web_data.get_market_summary()['nifty']['atm_iv'] == 18
    for r in rows:
        record = {'spot': 25000, 'broker_option_chain': [{'strike_price': 25000, 'expiry': r['Expiry']}]}
        (tmp_path / f"nifty_option_quotes_{r['Expiry']}.json").write_text(json.dumps(record))
    available = web_data.get_available_expiries('NIFTY')
    assert [r['expiry'] for r in available] == ['2026-12-22', '2027-01-05']
    assert web_data.get_option_chain_table('NIFTY')['expiry'] == '2026-12-22'
    assert web_data.get_option_chain_table('NIFTY', '2027-01-05')['dte'] is None
    assert web_data.get_trade_radar('NIFTY', '2027-01-05')['bias_action'] == 'Withheld'


def test_monitor_refresh_preserves_depth_and_broker_only_expiries(tmp_path, monkeypatch):
    monkeypatch.setattr(expiry_data, 'DATA', tmp_path)
    monkeypatch.setattr(collector_support, 'PRIVATE', tmp_path)
    monkeypatch.setattr(expiry_data, 'datetime', Clock)
    monkeypatch.setattr(expiry_data.base, 'INDICES', {'NIFTY': 'NIFTY 50'})
    monitor = expiry_data.ExpiryMonitor()
    expiries = ['2026-12-15', '2026-12-29', '2027-01-25', '2027-02-23', '2031-06-24']
    monitor.nfo = pd.DataFrame([
        dict(name='NIFTY', expiry=date.fromisoformat(day), strike=25000, instrument_type=kind,
             instrument_key=day+kind, tradingsymbol=day+kind)
        for day in expiries for kind in ('CE', 'PE', 'FUT')
    ])
    monkeypatch.setattr(monitor, 'masters', lambda *a: None)
    monkeypatch.setattr(monitor, 'history', lambda *a: None)
    stamp = Clock.now().isoformat()

    def request(client, path, params):
        assert (tmp_path / 'writer.lock').is_file()
        quotes = {}
        for _, name in params:
            if name.startswith('NSE:'):
                quotes[name] = {'last_price': 25000, 'timestamp': stamp}
            else:
                mid = 225 if name.endswith('CE') else 205 if name.endswith('PE') else 25021
                quotes[name] = {'timestamp': stamp, 'depth': {
                    'buy': [{'price': mid-.25, 'quantity': 75}],
                    'sell': [{'price': mid+.25, 'quantity': 75}]}}
        return quotes

    def chain(symbol, day):
        return [dict(expiry=day, strike_price=25000,
                     call_options=dict(instrument_key=day+'CE', option_greeks={'iv': 14}),
                     put_options=dict(instrument_key=day+'PE', option_greeks={'iv': 16}))]

    monkeypatch.setattr(monitor, 'request', request)
    client = SimpleNamespace(provider='Upstox', chain=chain)
    result = monitor.refresh_all(client, .06, .01, 3.)
    assert [r['Expiry'] for r in result['rows']] == expiries[1:4]
    first, *later = result['rows']
    assert first['Pricing model'] == 'Black-76'
    assert first['Synthetic future'] == 25020.05
    assert first['Month future LTP'] == 25021
    assert first['Black-76 ATM IV'] > 0
    assert all(r['IV'] == 15 and r['Synthetic future'] is None for r in later)
    assert all(r['Pricing model'] == 'Broker IV only' for r in later)
    assert (tmp_path / 'nifty_option_quotes_2027-01-25.json').is_file()


def test_futures_decorators_enter_writer_context(tmp_path, monkeypatch):
    monkeypatch.setattr(collector_support, 'PRIVATE', tmp_path)
    monitor = futures_data.FuturesMonitor()
    monitor.nfo = pd.DataFrame(columns=['name', 'expiry', 'instrument_type'])
    monkeypatch.setattr(monitor, 'masters', lambda *a: None)
    with pytest.raises(futures_data.MarketDataError, match='fewer than three'):
        monitor.refresh(None, tmp_path, 'NIFTY', now=Clock.now())
    assert (tmp_path / 'writer.lock').is_file()
    with pytest.raises(ValueError, match='Upstox'):
        futures_rolling.fetch_rolling(monitor, None, tmp_path, 'NIFTY')


def test_smile_retains_missing_atm_and_book_sizes():
    expiry = '2027-01-07'
    leg = {'option_greeks': {'iv': 14.42}, 'market_data': {'bid_qty': 20, 'ask_qty': 40}}
    raw = [{'expiry': expiry, 'strike_price': 84500, 'call_options': leg, 'put_options': leg},
           {'expiry': expiry, 'strike_price': 84600, 'call_options': {}, 'put_options': {}}]
    chain = chain_from_response(raw, expiry)
    assert chain.bid_qty.tolist() == [20, 20] and chain.ask_qty.tolist() == [40, 40]
    for strikes in (np.array([84500, 84600]), []):
        smile = smile_points(chain, strikes, 84605.19)
        assert smile['points'][2]['IV'] is None


def test_har_does_not_bridge_missing_training_or_target_sessions():
    days = sessions('2025-01-01', '2026-01-14')
    sample = pd.DataFrame({'Date': days, 'Source': 'fixture',
                           'RV': np.random.default_rng(42).uniform(.00005, .0001, len(days)),
                           'AvailableAt': [session_window(day)[1] for day in days]})
    def scores(frame):
        return evaluate(read_rv(frame.to_csv(index=False).encode()), horizons=(1,))
    full = scores(sample)
    assert '2026-01-01' in set(full.Origin)
    assert scores(sample[sample.Date != date(2026, 1, 2)]).empty
    assert scores(sample[sample.Date != date(2025, 12, 12)]).empty
