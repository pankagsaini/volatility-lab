"""Refresh the shared derivatives holiday schedule before publishing the desk."""
import argparse
import hashlib
import json
import re
import urllib.request
from datetime import date, datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from volatility_lab.core.annual_calendar import BASE_YEAR, dated_windows, validate_calendar, validate_year
from volatility_lab.core.derivatives_holidays import ISSUED, NOTICES, calendar_2027

NSE = 'https://www.nseindia.com/api/holiday-master?type=trading'
BSE = 'https://www.bseindia.com/static/markets/marketinfo/listholi'
SITE = 'https://raw.githubusercontent.com/pankagsaini/volatility-lab/public-site/'
FILE = 'exchange-calendar.json'


def fetch(url):
    host = urlsplit(url).hostname
    request = urllib.request.Request(url, headers={
        'User-Agent': 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36',
        'Referer': f'https://{host}/', 'Accept': '*/*'})
    with urllib.request.urlopen(request, timeout=18) as response:
        dest = urlsplit(response.url)
        if dest.scheme != 'https' or dest.hostname not in {host, host.replace('nseindia.com', 'nseindia.in')}:
            raise ValueError('Unexpected calendar redirect')
        body = response.read(5_000_001)
        if len(body) > 5_000_000:
            raise ValueError('Oversize calendar')
        return body.decode('utf-8')


def bse_page(read=fetch):
    # BSE publishes the table as static Angular data. Read text only, never execute JS.
    html = read(BSE)
    main = re.search(r'src="(/assets/includenew/js/main-[\w-]+\.js)"', html)
    if not main:
        raise ValueError('BSE application changed')
    root = 'https://www.bseindia.com/assets/includenew/js/'
    source = read('https://www.bseindia.com' + main[1])
    for route in ('static', 'markets'):
        link = re.search(r'path:"' + route + r'",loadChildren:\(\)=>import\("\./(chunk-[\w-]+\.js)"', source)
        if not link:
            raise ValueError('BSE calendar route changed')
        source = read(root + link[1])
    return source


def annual(rows, special):
    dates = [d for d in rows if d.weekday() < 5]
    if len(set(rows)) != len(rows) or any(d.year != special.year for d in rows):
        raise ValueError('Mixed or duplicate exchange dates')
    result = {'closed': sorted(d.isoformat() for d in dates), 'muhurat': special.isoformat()}
    validate_year(special.year, result)
    return special.year, result


def nse_calendars(text):
    years, specials = {}, {}
    for row in json.loads(text)['FO']:
        day = datetime.strptime(row['tradingDate'], '%d-%b-%Y').date()
        if day.strftime('%A') != row['weekDay']:
            raise ValueError('NSE weekday mismatch')
        years.setdefault(day.year, []).append(day)
        if re.search(r'laxmi|lakshmi|muhurat', row['description'], re.I):
            if day.year in specials:
                raise ValueError('Ambiguous NSE Muhurat date')
            specials[day.year] = day
    if not years or years.keys() != specials.keys():
        raise ValueError('NSE Muhurat date missing')
    return {year: annual(rows, specials[year])[1] for year, rows in years.items()}


def bse_calendars(text):
    title = r'title:"Trading Holidays for (?:the Calendar Year )?(\d{4}) - Equity Segment, Equity Derivatives? Segment\.?"'
    years = {}
    matches = list(re.finditer(title, text, re.I))
    for i, match in enumerate(matches):
        year = int(match[1])
        end = matches[i+1].start() if i+1 < len(matches) else len(text)
        section = text[match.end():end].split('},{id:"info', 1)[0]
        record = bse_table(year, section)
        if year in years and years[year] != record:
            raise ValueError(f'Conflicting BSE schedules for {year}')
        years[year] = record
    if not years:
        raise ValueError('BSE equity derivatives table missing')
    return years


def bse_table(year, section):
    table, notes = section.split('],notes:', 1)
    rows = []
    for stamp, weekday in re.findall(r'date:"([^"]+)",day:"([^"]+)"', table):
        day = datetime.strptime(stamp, '%d-%b-%y' if len(stamp.split('-')[-1]) == 2 else '%d-%b-%Y').date()
        if day.strftime('%A') != weekday or day.year != year:
            raise ValueError('BSE date mismatch')
        rows.append(day)
    if len(rows) != table.count('holiday:'):
        raise ValueError('Incomplete BSE table')
    note = re.search(r'Muhurat Trading[^"]{0,100}?([A-Za-z]+ \d{1,2}, \d{4})', notes.split(']', 1)[0], re.I)
    if not note:
        raise ValueError('BSE Muhurat date missing')
    special = datetime.strptime(note[1], '%B %d, %Y').date()
    if special.year != year:
        raise ValueError('BSE Muhurat year mismatch')
    return annual(rows, special)[1]


def merge(years, nse, bse, today):
    year, record = nse
    if nse != bse:
        raise ValueError(f'Exchange schedules differ (NSE {year}, BSE {bse[0]})')
    validate_year(year, record)
    if year == BASE_YEAR:
        return
    if not BASE_YEAR < year <= min(today.year + 1, BASE_YEAR + len(years) + 1):
        raise ValueError('Unexpected calendar horizon')
    previous = years.get(str(year))
    if previous:
        if previous['muhurat'] != record['muhurat'] or not set(previous['closed']) <= set(record['closed']):
            raise ValueError('Calendar removal or special-session change requires review')
        if any(d < today.isoformat() for d in set(record['closed']) - set(previous['closed'])):
            raise ValueError('Historical calendar change requires review')
    years[str(year)] = record


def include_circulars(years, today):
    """Preserve later amendments and keep feed freshness distinct from circulars."""
    if today < ISSUED:
        return {}
    record = calendar_2027()
    prior = years.get('2027')
    if prior is None:
        years['2027'] = record
    elif prior['muhurat'] != record['muhurat'] or not set(record['closed']) <= set(prior['closed']):
        raise ValueError('2027 checkpoint conflicts with verified trading circulars')
    return {'2027': {'issued': ISSUED.isoformat(), 'notices': NOTICES}}


def prior_release():
    manifest = fetch(SITE + 'release.sha256')
    match = re.search(r'^([0-9a-f]{64})  exchange-calendar\.json$', manifest, re.M)
    if not match:
        return {'schema': 1, 'years': {}}
    text = fetch(SITE + FILE)
    if hashlib.sha256(text.encode()).hexdigest() != match[1]:
        raise ValueError('Calendar release checksum mismatch')
    data = json.loads(text)
    validate_calendar(data)
    dated_windows(data)
    return data


class SessionConflict(ValueError):
    """The exchanges disagree or the clock cannot safely represent these periods."""


def dated_nfo(day):
    reply = json.loads(fetch('https://api.upstox.com/v2/market/timings/' + day.isoformat()))
    if reply.get('status') != 'success' or not isinstance(reply.get('data'), list):
        raise ValueError('Invalid market timings')
    # This published clock is shared by NSE and BSE dashboard consumers. A
    # disagreement belongs to the individual collectors' exchange-specific clocks.
    rows = [r for r in reply['data'] if r['exchange'] == 'NFO']
    bfo = [r for r in reply['data'] if r['exchange'] == 'BFO']
    def intervals(records):
        return sorted((r['start_time'], r['end_time']) for r in records)
    if intervals(rows) != intervals(bfo):
        raise SessionConflict('NFO and BFO dated hours differ')
    times = [datetime.fromtimestamp(value / 1000, ZoneInfo('Asia/Kolkata'))
             for pair in intervals(rows) for value in pair]
    if (len(times) > 4 or any(t.date() != day or t.second or t.microsecond for t in times)
            or any(a >= b for a, b in zip(times, times[1:]))):
        raise SessionConflict('Invalid or unsupported dated NFO hours')
    return [t.hour * 60 + t.minute for t in times]


def refresh_windows(years, windows, today, review_days=None):
    """Bridge a late annual release and keep separately confirmed special hours."""
    through = BASE_YEAR + len(years)
    first_unknown = date(through + 1, 1, 1)
    if review_days is None:
        review_days = set()
    days = {date.fromisoformat(key) for key in sorted(review_days)[:5]}
    if today.year > BASE_YEAR:
        # Check recent dates even after the annual list arrives. An annual
        # holiday table cannot supply Muhurat hours or identify working weekends.
        days.update(today - timedelta(days=i) for i in range(3)
                    if (today - timedelta(days=i)).year > BASE_YEAR)
    if today.year > through:
        print('::warning::Annual calendar pending. Reading dated NFO/BFO session timings.')
        missing = [first_unknown + timedelta(days=i) for i in range((today - first_unknown).days + 1)
                   if (first_unknown + timedelta(days=i)).isoformat() not in windows]
        days.update(missing[:5] + missing[-8:])
    for day in sorted(days):
        key = day.isoformat()
        try:
            hours = dated_nfo(day)
            review_days.discard(key)
        except SessionConflict as exc:
            review_days.add(key)
            print(f'::warning::Review dated hours for {day}: {exc}')
            continue
        except (OSError, ValueError, TypeError, KeyError, OverflowError) as exc:
            print(f'::warning::NFO/BFO timing unavailable for {day}: {type(exc).__name__}')
            continue
        if hours or (day < today and day.year > through and not windows.get(key)):
            windows[key] = hours

    # Avoid invalidating every historical fit on ordinary days. Never override a
    # listed closure with a normal broker clock. Keep real special sessions even
    # when their year becomes verified after the session has already happened.
    retained = {}
    for key, hours in windows.items():
        day = date.fromisoformat(key)
        if day.year > through:
            retained[key] = hours
            continue
        annual = years.get(key[:4])
        if not annual or not hours or day > today:
            continue
        if key == annual['muhurat']:
            if hours != [555, 945]:
                retained[key] = hours
        elif key not in annual['closed'] and (day.weekday() >= 5 or hours != [555, 945]):
            retained[key] = hours
    return retained


def publish(docs, data):
    years = validate_calendar(data)
    raw = json.dumps(years, sort_keys=True, separators=(',', ':'))
    script = docs / 'scripts/trading-sessions.js'
    source, count = re.subn(r'  const annual = .*?; // verified annual schedules',
                            '  const annual = ' + raw + '; // verified annual schedules',
                            script.read_text(encoding='utf8'), flags=re.ASCII)
    if count != 1:
        raise ValueError('Missing calendar insertion point')
    windows = json.dumps(dated_windows(data), sort_keys=True, separators=(',', ':'))
    source, count = re.subn(r'  const dated = .*?; // dated NFO timings', lambda _: '  const dated = ' + windows + '; // dated NFO timings', source)
    if count != 1:
        raise ValueError('Missing dated calendar insertion point')
    script.write_text(source, encoding='utf8', newline='\n')
    page = docs / 'index.html'
    token = hashlib.sha256(source.encode()).hexdigest()[:16].encode()
    html, count = re.subn(rb'trading-sessions\.js\?v=[\w-]+', b'trading-sessions.js?v=' + token, page.read_bytes())
    if count != 1:
        raise ValueError('Missing calendar asset')
    page.write_bytes(html)
    (docs / FILE).write_text(json.dumps(data, sort_keys=True, indent=2) + '\n', encoding='utf8', newline='\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--checkpoint', type=Path, required=True)
    parser.add_argument('--published-only', action='store_true', help='Load the verified release for archive jobs')
    parser.add_argument('--docs', type=Path, default=Path('docs'))
    args = parser.parse_args()
    checked = datetime.now(ZoneInfo('Asia/Kolkata'))
    today = checked.date()
    previous = {'schema': 1, 'years': {}}
    if args.checkpoint.exists():
        previous = json.loads(args.checkpoint.read_bytes())
    else:
        try:
            previous = prior_release()
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise RuntimeError('Previous calendar and checkpoint unavailable. Retry to preserve the verified release.') from exc
    years = validate_calendar(previous)
    windows = dated_windows(previous).copy()
    if args.published_only:
        args.checkpoint.parent.mkdir(parents=True, exist_ok=True)
        # Each archive import independently verifies NFO/BFO hours for the actual day.
        args.checkpoint.write_text(json.dumps(previous), encoding='utf8')
        return
    circulars = include_circulars(years, today)
    results, unavailable = {}, []
    for name, load in [('NSE', lambda: nse_calendars(fetch(NSE))), ('BSE', lambda: bse_calendars(bse_page()))]:
        try:
            results[name] = load()
            for year, record in sorted(results[name].items()):
                print(name, year, len(record['closed']), 'weekday holidays')
        except (OSError, ValueError, KeyError, TypeError) as exc:
            if isinstance(exc, OSError):
                unavailable.append(name)
            print(f'::warning::{name} calendar unavailable: {type(exc).__name__} {str(exc)[:100]}')
    review = set(previous.get('review_years', []))
    for key in circulars:
        year = int(key)
        for schedule in results.values():
            if year in schedule and schedule[year] != years[key]:
                review.add(year)
    if len(results) == 2:
        for year in sorted(results['NSE'].keys() & results['BSE'].keys()):
            if year >= BASE_YEAR:
                try:
                    merge(years, (year, results['NSE'][year]), (year, results['BSE'][year]), today)
                    review.discard(year)
                except ValueError as exc:
                    if year > BASE_YEAR:
                        review.add(year)
                    print('::warning::', exc)
    through = BASE_YEAR + len(years)
    print('Verified exchange calendar through', through)
    review_days = set(previous.get('review_days', []))
    windows = refresh_windows(years, windows, today, review_days)
    successes = dict(previous.get('source_success_at', {}))
    for name in results:
        successes[name] = checked.isoformat()
    if through == today.year and today.month >= 10:
        prefix = '::warning::' if today >= date(today.year, 12, 24) else ''
        print(f'{prefix}Awaiting matching NSE and BSE trading holidays for {through + 1}')
    data = {'schema': 1, 'years': years, 'verified_through': through,
            'dated_nfo': windows, 'review_years': sorted(review), 'circulars': circulars,
            'checked_at': checked.isoformat(), 'sources': [NSE, BSE],
            'source_success_at': successes, 'source_unavailable': unavailable, 'review_days': sorted(review_days),
            'source_years': {name: max(result) for name, result in results.items()}}
    publish(args.docs, data)
    args.checkpoint.parent.mkdir(parents=True, exist_ok=True)
    args.checkpoint.write_bytes((args.docs / FILE).read_bytes())


if __name__ == '__main__':
    main()
