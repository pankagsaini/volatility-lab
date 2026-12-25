"""Rollover fixtures exercise the same publication files used by both clocks."""
import json
import os
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from scripts import refresh_exchange_calendar as refresh
from volatility_lab.core.annual_calendar import validate_calendar

ROOT = Path(__file__).resolve().parents[2]


def test_verified_2027_sessions_are_identical_on_both_clocks():
    from volatility_lab.core import market_calendar as clock

    assert clock.sourced_year_at(date(2026, 12, 22)) == 2026
    assert clock.sourced_year_at(date(2026, 12, 23)) == 2027
    assert clock.last_trading_day_on_or_before(date(2027, 1, 26)) == date(2027, 1, 25)
    assert clock.last_trading_day_on_or_before(date(2027, 4, 15)) == date(2027, 4, 13)
    days = [date(2027, 1, 1) + timedelta(days=i) for i in range(365)]
    expected = {d.isoformat(): clock.session_window(d) is not None for d in days}
    assert expected["2027-06-15"] and not expected["2027-06-16"]
    assert expected["2027-10-11"] and expected["2027-11-01"]
    assert not expected["2027-10-29"]  # Special session times still unannounced.
    assert sum(expected.values()) == 251
    js = (ROOT / "docs/scripts/trading-sessions.js").read_text(encoding="utf-8")
    subprocess.run(["node", "-"], input=js + """
const expected = """ + json.dumps(expected) + """;
for (const [day, open] of Object.entries(expected)) {
  if (!TradingSessions.sourced(day) || !!TradingSessions.session(day) !== open) throw Error(day);
}
""", text=True, check=True)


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
        nse, bse = (year, refresh.nse_calendars(n)[year]), (year, refresh.bse_calendars(b)[year])
        assert nse == bse
        refresh.merge(years, nse, bse, date(year - 1, 12, 15))
    validate_calendar({'schema': 1, 'years': years})
    prior = json.dumps(years)
    with pytest.raises(ValueError, match='differ'):
        refresh.merge(years, nse, (2026, {}), date(2028, 12, 15))
    assert json.dumps(years) == prior
    with pytest.raises(ValueError):
        refresh.bse_calendars(b.replace('Equity Derivative Segment', 'Currency Segment'))
    with pytest.raises(ValueError):
        refresh.nse_calendars(n.replace('Monday', 'Tuesday'))
    with pytest.raises(ValueError):
        validate_calendar({'schema': 1, 'years': {'2029': bse[1]}})


@pytest.mark.parametrize('both_published', [False, True])
def test_publisher_selects_only_years_available_from_both_exchanges(tmp_path, monkeypatch, both_published):
    class Clock(refresh.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2026, 12, 15, 17, tzinfo=tz)

    current, following = feeds(2026), feeds(2027)
    nse = json.dumps({'FO': json.loads(following[0])['FO'] + json.loads(current[0])['FO']})
    # NSE's newer year appears first. BSE's newer table follows last year's.
    bse = current[1] + ('},{id:"info2",' + following[1] if both_published else '')
    docs = tmp_path / 'docs'
    shutil.copytree(ROOT/'docs/scripts', docs/'scripts')
    (docs/'index.html').write_text('trading-sessions.js?v=test')
    checkpoint = tmp_path / 'verified.json'
    checkpoint.write_text(json.dumps({'schema': 1, 'years': {}}))
    monkeypatch.setattr(refresh, 'datetime', Clock)
    monkeypatch.setattr(refresh, 'fetch', lambda url: nse)
    monkeypatch.setattr(refresh, 'bse_page', lambda: bse)
    monkeypatch.setattr(sys, 'argv', ['refresh', '--checkpoint', str(checkpoint), '--docs', str(docs)])
    refresh.main()
    published = json.loads(checkpoint.read_bytes())
    expected = 2027 if both_published else 2026
    assert published['source_years'] == {'NSE': 2027, 'BSE': expected}
    assert published['verified_through'] == expected
    assert ('2027' in published['years']) is both_published


def test_accepted_calendar_drives_forecast_and_browser(tmp_path):
    docs = tmp_path / 'docs'
    (docs / 'scripts').mkdir(parents=True)
    shutil.copy(ROOT/'docs/scripts/trading-sessions.js', docs/'scripts')
    (docs/'index.html').write_text('<script src="scripts/trading-sessions.js?v=fixture"></script>')
    n, _ = feeds(2027)
    record = refresh.nse_calendars(n)[2027]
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
    monkeypatch.setattr(refresh, 'include_circulars', lambda years, today: {})
    docs = tmp_path/'docs'
    shutil.copytree(ROOT/'docs/scripts', docs/'scripts')
    (docs/'index.html').write_text('trading-sessions.js?v=test')
    nse, _ = feeds(2027)
    years = {'2027': refresh.nse_calendars(nse)[2027]}
    checkpoint = tmp_path/'verified.json'
    checkpoint.write_text(json.dumps({'schema': 1, 'years': years}))
    def outage(*args):
        raise OSError('outage')
    monkeypatch.setattr(refresh, 'fetch', outage)
    monkeypatch.setattr(refresh, 'bse_page', outage)
    monkeypatch.setattr(sys, 'argv', ['refresh', '--checkpoint', str(checkpoint), '--docs', str(docs)])
    refresh.main()
    assert json.loads(checkpoint.read_bytes())['years'] == years


def test_dated_rollover_preserves_estimates_and_bounds_the_session(tmp_path, monkeypatch):
    monkeypatch.setattr(refresh, 'include_circulars', lambda years, today: {})
    class Clock(refresh.datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, 5, 17, tzinfo=tz)

    def timing(day):
        assert day <= date(2027, 1, 5)
        return [555, 945] if day.weekday() < 5 else []

    def outage(*args):
        raise OSError('no annual calendar')

    docs = tmp_path/'docs'
    shutil.copytree(ROOT/'docs/scripts', docs/'scripts')
    (docs/'index.html').write_text('trading-sessions.js?v=test')
    checkpoint = tmp_path/'verified.json'
    checkpoint.write_text(json.dumps({'schema': 1, 'years': {}}))
    monkeypatch.setattr(refresh, 'datetime', Clock)
    monkeypatch.setattr(refresh, 'dated_nfo', timing)
    monkeypatch.setattr(refresh, 'fetch', outage)
    monkeypatch.setattr(refresh, 'bse_page', outage)
    monkeypatch.setattr(sys, 'argv', ['refresh', '--checkpoint', str(checkpoint), '--docs', str(docs)])
    refresh.main()
    data = json.loads(checkpoint.read_bytes())
    assert data['verified_through'] == 2026 and data['years'] == {}
    assert set(data['dated_nfo']) == {f'2027-01-{n:02}' for n in range(1, 6)}
    monkeypatch.setattr(sys, 'argv', ['refresh', '--checkpoint', str(checkpoint), '--published-only'])
    refresh.main()
    assert json.loads(checkpoint.read_bytes()) == data
    code = """
from datetime import datetime, date
from volatility_lab.core.market_calendar import completed_session, session_window, expiry_close, CalendarHorizonError
from volatility_lab.forecasting.expiry_forecast import estimated_session_count
assert completed_session(datetime.fromisoformat('2027-01-05T17:00:00+05:30')) == date(2027,1,5)
assert completed_session(datetime.fromisoformat('2027-01-04T09:30:00+05:30')) == date(2027,1,1)
assert session_window('2027-01-02') is None
assert expiry_close('2027-01-05').strftime('%H:%M') == '15:30'
assert estimated_session_count('2027-01-05','2027-01-12') == 5
try:
    session_window('2027-01-06')
except CalendarHorizonError:
    pass
else:
    raise AssertionError('missing evidence must stay unknown')
"""
    subprocess.run([sys.executable, '-c', code], env=dict(os.environ, VL_EXCHANGE_CALENDAR=str(checkpoint)), cwd=ROOT, check=True)
    script = (docs/'scripts/trading-sessions.js').read_text()
    subprocess.run(['node', '-'], input=script + """
const assert = require('assert/strict');
assert.equal(TradingSessions.previous('2027-01-04'), '2027-01-01');
assert.equal(TradingSessions.annualSourced('2027-01-04'), false);
assert.equal(TradingSessions.session('2027-01-05').endMins, 945);
assert.equal(TradingSessions.expiryMillis('2027-01-05'), Date.parse('2027-01-05T15:30:00+05:30'));
assert.equal(TradingSessions.session('2027-01-06'), null);
const evidence = {day:'2027-01-06', startMins:555, endMins:945};
TradingSessions.applyDated(evidence, '2027-01-05T10:00:00+05:30');
assert.equal(TradingSessions.session('2027-01-06'), null);
TradingSessions.applyDated(evidence, '2027-01-06T10:00:00+05:30');
assert.equal(TradingSessions.session('2027-01-06').startMins, 555);
assert.equal(TradingSessions.session('2027-01-07'), null);
""", text=True, check=True)


def test_dated_hours_validate_segment_day_and_duplicates(monkeypatch):
    day = date(2027, 1, 4)
    row = {'exchange': 'NFO', 'start_time': 1799034300000, 'end_time': 1799057700000}
    rows = [row, {**row, 'exchange': 'BFO'}]
    monkeypatch.setattr(refresh, 'fetch', lambda url: json.dumps({'status': 'success', 'data': rows}))
    assert refresh.dated_nfo(day) == [555, 945]
    with pytest.raises(ValueError):
        refresh.dated_nfo(date(2027, 1, 5))
    rows.append(row)
    with pytest.raises(ValueError):
        refresh.dated_nfo(day)
    rows[:] = [row]
    with pytest.raises(ValueError, match='NFO and BFO'):
        refresh.dated_nfo(day)


def test_annual_arrival_keeps_confirmed_hours_in_both_clocks(tmp_path, monkeypatch):
    nse, _ = feeds(2027)
    years = {'2027': refresh.nse_calendars(nse)[2027]}
    day = date(2027, 11, 7)
    prior = {'2027-01-26': [555, 945], '2027-01-27': [555, 945], '2027-01-30': [555, 945]}

    def timing(d):
        if d == day:
            return [800, 860]
        return [] if d.weekday() >= 5 else [555, 945]

    monkeypatch.setattr(refresh, 'dated_nfo', timing)
    windows = refresh.refresh_windows(years, prior, day)
    assert windows == {'2027-01-30': [555, 945], '2027-11-07': [800, 860]}

    def outage(d):
        raise OSError('unavailable')

    monkeypatch.setattr(refresh, 'dated_nfo', outage)
    assert refresh.refresh_windows(years, windows.copy(), day) == windows
    docs = tmp_path/'docs'
    shutil.copytree(ROOT/'docs/scripts', docs/'scripts')
    (docs/'index.html').write_text('trading-sessions.js?v=test')
    refresh.publish(docs, {'schema': 1, 'years': years, 'dated_nfo': windows})
    env = dict(os.environ, VL_EXCHANGE_CALENDAR=str(docs / refresh.FILE))
    code = """from volatility_lab.core.market_calendar import is_trading_day, session_window, expiry_close
assert is_trading_day('2027-01-30', include_special=True)
assert session_window('2027-01-26') is None
assert expiry_close('2027-11-07').strftime('%H:%M') == '14:20'
assert session_window('2027-11-07')[0].strftime('%H:%M') == '13:20'
"""
    subprocess.run([sys.executable, '-c', code], env=env, cwd=ROOT, check=True)
    script = (docs / 'scripts/trading-sessions.js').read_text()
    subprocess.run(['node', '-'], input=script + """
const assert = require('assert/strict');
assert.equal(TradingSessions.session('2027-01-26'), null);
assert.equal(TradingSessions.session('2027-01-30').label, 'SPECIAL SESSION');
assert.equal(TradingSessions.session('2027-11-07').startMins, 800);
assert.equal(TradingSessions.expiryMillis('2027-11-07'), Date.parse('2027-11-07T14:20:00+05:30'));
""", text=True, check=True)


def test_joint_split_clock_preserves_break_and_rejects_conflicts(tmp_path, monkeypatch):
    day = date(2027, 1, 4)
    midnight = int(refresh.datetime.fromisoformat('2027-01-04T00:00:00+05:30').timestamp()*1000)
    rows = [dict(exchange=ex, start_time=midnight+start*60000, end_time=midnight+end*60000)
            for ex in ('BFO','NFO') for start,end in [(690,750),(555,600)]]
    monkeypatch.setattr(refresh, 'fetch', lambda url: json.dumps({'status':'success', 'data':rows}))
    hours = refresh.dated_nfo(day)
    assert hours == [555,600,690,750]
    docs = tmp_path/'docs'
    (docs/'scripts').mkdir(parents=True)
    shutil.copy(ROOT/'docs/scripts/trading-sessions.js',docs/'scripts')
    (docs/'index.html').write_text('trading-sessions.js?v=test')
    refresh.publish(docs, {'schema':1,'years':{},'dated_nfo':{day.isoformat():hours}})
    env = dict(os.environ, VL_EXCHANGE_CALENDAR=str(docs/refresh.FILE))
    code = '''from datetime import datetime
from volatility_lab.core.market_calendar import session_window
def window(hour):
    return session_window(datetime.fromisoformat('2027-01-04T'+hour+':00+05:30'))
assert window('10:30') is None
assert window('09:45')[1].strftime('%H:%M') == '10:00'
assert window('11:30')[0].strftime('%H:%M') == '11:30'
assert session_window('2027-01-04')[1].strftime('%H:%M') == '12:30'
'''
    subprocess.run([sys.executable,'-c',code],env=env,cwd=ROOT,check=True)
    script = (docs/'scripts/trading-sessions.js').read_text()
    subprocess.run(['node','-'],input=script+'''
const assert = require('assert/strict'), d='2027-01-04';
assert.deepEqual(TradingSessions.rollingCalendar()[d], [555,750,600,690]);
assert.equal(TradingSessions.expirySession(d,'SENSEX').hours.windows[1].startMins,690);
assert.equal(TradingSessions.expirySession(d,'NIFTY').hours.windows[0].endMins,600);
''',text=True,check=True)
    # A conflicting correction stays actionable until both exchanges agree.
    rows[0]['start_time'] -= 60000
    flagged = set()
    with pytest.raises(refresh.SessionConflict):
        refresh.dated_nfo(day)
    original = refresh.dated_nfo
    monkeypatch.setattr(refresh,'dated_nfo',lambda d: original(day) if d==day else [])
    assert refresh.refresh_windows({}, {str(day):hours}, day, flagged)[str(day)] == hours
    assert flagged == {str(day)}
    rows[0]['start_time'] += 60000
    refresh.refresh_windows({}, {str(day):hours}, day, flagged)
    assert not flagged
    for bad in ([555,600,590,620],[600,555],[555,600,600,750],[555,600,660]):
        with pytest.raises(ValueError):
            refresh.dated_windows({'dated_nfo':{str(day):bad}})


def test_failed_sources_cannot_refresh_success_timestamps(tmp_path, monkeypatch):
    from scripts.continuity import calendar_alerts
    prior = '2026-12-10T08:00:00+05:30'
    checkpoint = tmp_path/'verified.json'
    checkpoint.write_text(json.dumps({'schema':1,'years':{},'source_success_at':{'NSE':prior,'BSE':prior}}))
    (tmp_path/'scripts').mkdir()
    shutil.copy(ROOT/'docs/scripts/trading-sessions.js', tmp_path/'scripts')
    (tmp_path/'index.html').write_text('trading-sessions.js?v=test')
    def outage(*args):
        raise OSError('no response')
    monkeypatch.setattr(refresh,'fetch',outage)
    monkeypatch.setattr(refresh,'bse_page',outage)
    monkeypatch.setattr(refresh,'dated_nfo',outage)
    monkeypatch.setattr(sys,'argv',['refresh','--checkpoint',str(checkpoint),'--docs',str(tmp_path)])
    refresh.main()
    data = json.loads(checkpoint.read_bytes())
    assert data['source_success_at']=={'NSE':prior,'BSE':prior}
    now = refresh.datetime.fromisoformat(data['checked_at'])
    alerts = calendar_alerts(now,data)
    assert all(any(x+' calendar refresh failed' in msg and prior in msg for msg in alerts) for x in ('NSE','BSE'))
    data['review_days']=['2027-01-04']
    assert any('2027-01-04' in msg for msg in calendar_alerts(now,data))


def test_one_short_network_outage_keeps_evidence_and_escalates_staleness(capsys):
    from scripts.continuity import calendar_alerts, HOUR
    now = refresh.datetime.fromisoformat('2026-12-25T21:00:00+05:30')
    years = {}
    circulars = refresh.include_circulars(years, now.date())
    data = dict(schema=1, checked_at=now.isoformat(), verified_through=2027, years=years,
                circulars=circulars, source_years={'BSE':2026}, source_unavailable=['NSE'],
                source_success_at={'BSE':now.isoformat(), 'NSE':(now-3*HOUR).isoformat()})
    assert not calendar_alerts(now, data)
    assert 'NSE calendar refresh failed' in capsys.readouterr().out
    assert calendar_alerts(now+4*HOUR, data)
    for changes in [dict(circulars={}), dict(source_unavailable=[]), dict(source_years={}),
                    dict(review_years=[2027]), dict(source_success_at={'NSE':(now+HOUR).isoformat(),
                                                                       'BSE':now.isoformat()})]:
        assert any('NSE calendar refresh failed' in x for x in calendar_alerts(now, dict(data, **changes)))
