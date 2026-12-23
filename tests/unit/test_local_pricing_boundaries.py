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
    rows = [row, dict(row, Expiry='2028-01-04'), dict(row, Expiry='2026-12-22', IV=18)]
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
    assert [r['expiry'] for r in available] == ['2026-12-22', '2028-01-04']
    assert web_data.get_option_chain_table('NIFTY')['expiry'] == '2026-12-22'
    assert web_data.get_option_chain_table('NIFTY', '2028-01-04')['dte'] is None
    assert web_data.get_trade_radar('NIFTY', '2028-01-04')['bias_action'] == 'Withheld'


def test_monitor_refresh_preserves_depth_and_broker_only_expiries(tmp_path, monkeypatch):
    monkeypatch.setattr(expiry_data, 'DATA', tmp_path)
    monkeypatch.setattr(collector_support, 'PRIVATE', tmp_path)
    monkeypatch.setattr(expiry_data, 'datetime', Clock)
    monkeypatch.setattr(expiry_data.base, 'INDICES', {'NIFTY': 'NIFTY 50'})
    monitor = expiry_data.ExpiryMonitor()
    expiries = ['2026-12-15', '2026-12-29', '2028-01-25', '2028-02-29', '2031-06-24']
    monitor.nfo = pd.DataFrame([
        dict(name='NIFTY', expiry=date.fromisoformat(day), strike=25000, instrument_type=kind,
             instrument_key=day+kind, lot_size=65, tradingsymbol=day+kind)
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
    assert (tmp_path / 'nifty_option_quotes_2028-01-25.json').is_file()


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



def test_future_or_conflicting_books_cannot_price_atm_with_listed_future():
    from volatility_lab.pricing.synthetic_future import calculate
    from volatility_lab.core.quote_quality import assess_quote
    expiry, t = '2026-12-29', '2026-12-11T15:20:00+05:30'
    later = '2026-12-11T15:20:04+05:30'
    future = dict(expiry=expiry, lot_size=65, timestamp=t, bid=25020.75, ask=25021.25, bid_qty=75, ask_qty=75)
    for fields, expected in [({'timestamp':t}, True), ({'timestamp':later}, False),
                             ({'timestamp':t, 'quote_timestamp':'2026-12-09T13:00:00+05:30'}, False)]:
        rows = [dict(expiry=expiry, strike=25000, option_type=k, bid=m-.25, ask=m+.25, bid_qty=75,
                     ask_qty=75, **fields) for k,m in [('CE',225),('PE',205)]]
        result = calculate(rows,25000,rate=.06,years=18/365,future_quote=future,expiry=expiry,
                           as_of=t,spot_timestamp=t,dividend=.01)
        assert (result['Model ATM IV'] is not None) is expected
        assert (result['Synthetic future'] is not None) is expected
    assert assess_quote({'timestamp':later},t,3)['reason'] == 'stale_or_future_quote'


def test_futures_live_legs_roll_at_expiry_and_preserve_final_candle():
    from volatility_lab.core.quote_status import futures_display_pairs
    day = '2026-12-29'
    master = pd.DataFrame([dict(name='NIFTY', instrument_type='FUT', expiry=x)
                           for x in [day, '2027-01-25', '2027-02-23', '2027-03-30']])
    def at(t):
        return pd.Timestamp(day+'T'+t+'+05:30')
    def leg(expiry, stamp, now, receipt=None):
        quote = {'timestamp':at(stamp), 'depth':{'buy':[{'price':25000,'quantity':75}],
                                                  'sell':[{'price':25001,'quantity':75}]}}
        return {'expiry':expiry, 'quote':futures_data.quote_value(
            quote,at(now),expiry=expiry,received=at(receipt) if receipt else None)}
    after = at('15:30:05')
    assert str(futures_data.contracts(master,'NIFTY',after).expiry.iloc[0]) == '2027-01-25'
    assert str(futures_data.contracts(master,'NIFTY',after,history=True).expiry.iloc[0]) == day
    for stamp, now, receipt in [('15:29:58','15:30:05',None), ('11:00:04','11:00:00',None),
                                ('09:14:00','09:15:02',None), ('10:59:59','11:00:00','10:59:58')]:
        assert leg(day,stamp,now,receipt)['quote']['Price'] is None
    legs = [leg(e,'15:29:58','15:29:59') for e in (day,'2027-01-25')]
    result = {'legs':legs,'pairs':[futures_data.quote_pair(*legs)]}
    assert futures_display_pairs(result,True,at('15:29:59'))[0]['Buy spread'] == 1
    assert futures_display_pairs(result,True,after)[0]['Buy spread'] is None
    assert result['pairs'][0]['Buy spread'] == 1


def test_radar_uses_captured_strike_and_both_clocks(tmp_path, monkeypatch):
    monkeypatch.setattr(web_data,'DATA',tmp_path)
    monkeypatch.setattr(web_data,'datetime',Clock)
    monkeypatch.setattr(option_context,'load_daily_context',lambda *a,**kw: [])
    monkeypatch.setattr(option_context,'recorded_forecast_context',lambda *a,**kw: {})
    expiry = '2026-12-29'
    t, receipt = '2026-12-15T15:29:59+05:30', '2026-12-15T15:30:01+05:30'
    row = {'Instrument':'NIFTY','Expiry':expiry,'As of':t,'Retrieved at':receipt,'Price':25075,
           'ATM strike':25050,'IV':14,'IV-RV Spread':3}
    monkeypatch.setattr(expiry_data,'load_snapshot',lambda *a,**kw: {'rows':[row]})
    def strike(k,p):
        leg={'market_data':{'ltp':p}}
        return dict(expiry=expiry,strike_price=k,call_options=leg,put_options=leg)
    payload={'provider':'Upstox','valuation':t,'broker_received_at':receipt,
             'broker_option_chain':[strike(25050,200),strike(25100,300)]}
    path = tmp_path / f'nifty_option_quotes_{expiry}.json'
    path.write_text(json.dumps(payload))
    radar = web_data.get_trade_radar('NIFTY')
    assert (radar['atm_strike'],radar['straddle_ltp'],radar['straddle_be_low']) == (25050,400,24650)
    for key in ['valuation','broker_received_at']:
        for mismatch in ['2026-12-10T09:15:00+05:30','2026-12-15T15:35:00+05:30']:
            path.write_text(json.dumps({**payload,key:mismatch}))
            assert web_data.get_trade_radar('NIFTY')['straddle_ltp'] is None
    row['Retrieved at'] = '2026-12-15T15:30:09+05:30'
    assert web_data.get_trade_radar('NIFTY')['bias_action'] == 'Withheld'
