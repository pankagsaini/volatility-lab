"""Rollover fixtures exercise the same publication files used by both clocks."""
import json
import os
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from scripts import refresh_exchange_calendar as refresh
from volatility_lab.core.annual_calendar import validate_calendar

ROOT = Path(__file__).resolve().parents[2]


def example(year):
    # Synthetic list for parser and rollover testing only.
    holidays = {date(year, 1, 26), date(year, 8, 15), date(year, 10, 2), date(year, 12, 25)}
    holidays.update(date(year, month, 12) for month in range(1, 13))
    holidays.update(date(year, 3, d) for d in (5, 8, 15))
    special = date(year, 11, 7)
    holidays.add(special)
    return sorted(holidays), special


def feeds(year):
    days, special = example(year)
    nse = {'FO': [{'tradingDate': d.strftime('%d-%b-%Y'), 'weekDay': d.strftime('%A'),
                   'description': 'Diwali Laxmi Pujan*' if d == special else 'Holiday'} for d in days]}
    def row(d):
        return '{holiday:"Holiday",date:"%s",day:"%s"}' % (d.strftime('%d-%b-%y'), d.strftime('%A'))
    rows = ','.join(row(d) for d in days if d.weekday() < 5)
    bse = (f'title:"Trading Holidays for {year} - Equity Segment, Equity Derivative Segment",rows:[{rows}],'
           f'notes:["Muhurat Trading will be conducted on {special.strftime("%A, %B %d, %Y")}."]')
    return json.dumps(nse), bse


def test_two_exchanges_roll_over_together_and_preserve_verified_years():
    years = {}
    for year in (2027, 2028, 2029):
        n, b = feeds(year)
        nse, bse = refresh.nse_calendar(n), refresh.bse_calendar(b)
        assert nse == bse
        refresh.merge(years, nse, bse, date(year - 1, 12, 15))
    validate_calendar({'schema': 1, 'years': years})
    prior = json.dumps(years)
    with pytest.raises(ValueError, match='differ'):
        refresh.merge(years, nse, (2026, {}), date(2028, 12, 15))
    assert json.dumps(years) == prior
    with pytest.raises(ValueError):
        refresh.bse_calendar(b.replace('Equity Derivative Segment', 'Currency Segment'))
    with pytest.raises(ValueError):
        refresh.nse_calendar(n.replace('Monday', 'Tuesday'))
    with pytest.raises(ValueError):
        validate_calendar({'schema': 1, 'years': {'2029': bse[1]}})


def test_accepted_calendar_drives_forecast_and_browser(tmp_path):
    docs = tmp_path / 'docs'
    (docs / 'scripts').mkdir(parents=True)
    shutil.copy(ROOT/'docs/scripts/trading-sessions.js', docs/'scripts')
    (docs/'index.html').write_text('<script src="scripts/trading-sessions.js?v=fixture"></script>')
    n, _ = feeds(2027)
    record = refresh.nse_calendar(n)[1]
    refresh.publish(docs, {'schema': 1, 'years': {'2027': record}})
    env = dict(os.environ, VL_EXCHANGE_CALENDAR=str(docs / refresh.FILE))
    # Use the real training horizon. Jan 25 and 27 trade and Jan 26 is closed.
    code = """from volatility_lab.core.market_calendar import is_trading_day, session_window, LAST_SOURCED_HOLIDAY_YEAR
assert LAST_SOURCED_HOLIDAY_YEAR == 2027 and is_trading_day('2027-01-25')
assert not is_trading_day('2027-01-26')
assert is_trading_day('2027-11-07', include_special=True) and session_window('2027-11-07') is None
from volatility_lab.forecasting.expiry_forecast import sessions
assert len(sessions('2027-01-25', '2027-01-27')) == 2
from scripts.publish_live_state import withhold_provisional_forecasts
row = {'expiry':'2027-01-27', 'training_through':'2027-01-22', 'egarch':14, 'sessions':3}
withhold_provisional_forecasts([row])
assert 'egarch' not in row and 'revised' in row['status']
"""
    subprocess.run([sys.executable, '-c', code], env=env, cwd=ROOT, check=True)
    script = (docs / 'scripts/trading-sessions.js').read_text()
    subprocess.run(['node', '-'], input=script + """
const assert = require('assert/strict');
assert(TradingSessions.session('2027-01-25'));
assert.equal(TradingSessions.session('2027-01-26'), null);
assert.equal(TradingSessions.session('2027-11-07'), null);
assert.equal(TradingSessions.sourced('2028-01-03'), false);
""", text=True, check=True)


def test_source_outage_retains_checkpoint(tmp_path, monkeypatch):
    docs = tmp_path/'docs'
    shutil.copytree(ROOT/'docs/scripts', docs/'scripts')
    (docs/'index.html').write_text('trading-sessions.js?v=test')
    nse, _ = feeds(2027)
    years = {'2027': refresh.nse_calendar(nse)[1]}
    checkpoint = tmp_path/'verified.json'
    checkpoint.write_text(json.dumps({'schema': 1, 'years': years}))
    def outage(*args):
        raise OSError('outage')
    monkeypatch.setattr(refresh, 'fetch', outage)
    monkeypatch.setattr(refresh, 'bse_page', outage)
    monkeypatch.setattr(sys, 'argv', ['refresh', '--checkpoint', str(checkpoint), '--docs', str(docs)])
    refresh.main()
    assert json.loads(checkpoint.read_bytes())['years'] == years
