"""Export paired, traded Dhan ATM candles. Keep the strike and expiry fixed after entry."""
import argparse
from collections import defaultdict
from datetime import date, datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import sys
from zipfile import ZipFile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import dhan_options_downloader as dhan
from scripts.download_secondary_atm_history import START, END, selectors
from scripts.export_secondary_atm_history import listed_expiries, STRIKE_STEPS
from scripts.rebuild_backtest_archive import GEOMETRY, IST, SECONDARY, prior_session, published_closes, realised_vol
from volatility_lab.backtest.broker_charges import rates
from volatility_lab.storage.unified_history import positive, _center

FAMILIES = {'SENSEX':'SENSEX_WEEK', 'FINNIFTY':'FINNIFTY_MONTH', 'MIDCPNIFTY':'MIDCPNIFTY_MONTH'}


def traded_leg(data, i, step):
    strike, spot, close, low, high, volume = (data[k][i] for k in ('strike','spot','close','low','high','volume'))
    if not all(positive(x) for x in (strike, spot, close, low, high, volume)) or not low <= close <= high:
        return None
    if strike != _center(spot, step):
        return None
    iv, oi = data['iv'][i], data['oi'][i]
    return strike, spot, close, iv if positive(iv) else None, oi if oi is not None and oi >= 0 else None


def paired_minutes(path, family, start, end):
    symbol, cycle = family.split('_')
    step = STRIKE_STEPS[symbol]
    result = {}
    with ZipFile(path) as bundle:
        receipt = json.loads(bundle.read('manifest.json'))['sha256']
        for key, endpoint, request in selectors(family, start, end):
            if key == 'spot':
                continue
            raw = bundle.read(key+'.json')
            if sha256(raw).hexdigest() != receipt[key]:
                raise ValueError(f'Bad checksum in {path.name}/{key}')
            body = json.loads(raw)
            if (body['provider'], body['endpoint'], body['request']) != ('Dhan', endpoint, request):
                raise ValueError(f'Unexpected contract request in {path.name}/{key}')
            candles, _ = dhan.normalize_candles(body['response'], endpoint, request)
            result[key] = {t:leg for i,t in enumerate(candles['timestamp'])
                           if (leg := traded_leg(candles, i, step))}
    for ordinal in (1, 2):
        calls, puts = (result[f'{cycle}_{ordinal}_ATM_{side}'] for side in ('CALL','PUT'))
        for t in sorted(calls.keys() & puts.keys()):
            call, put = calls[t], puts[t]
            if call[0] != put[0] or call[1] != put[1]:
                continue
            # Dhan labels each minute by its opening time. Its close first exists one minute later.
            stamp = datetime.fromtimestamp(t+60, IST)
            if start <= stamp.date() < end:
                yield str(stamp.date()), ordinal, {
                    'at':stamp.isoformat(), 'spot':call[1], 'atm':call[0], 'rr25':None, 'bf25':None,
                    'chain':[[call[0],call[2],call[3],None,call[4],None,put[2],put[3],None,put[4],None]],
                    'source':path.name}


def write(path, obj):
    raw = json.dumps(obj, separators=(',',':'), allow_nan=False).encode()
    path.write_bytes(raw)
    return sha256(raw).hexdigest()


def build(archive, masters, research, output):
    output.mkdir(parents=True, exist_ok=True)
    expiry_calendar = listed_expiries()
    closes = published_closes(SECONDARY, research=research)
    listings = sorted(json.loads(masters.read_bytes()), key=lambda m:m['day'])
    manifest = {'schema':1, 'geometry':GEOMETRY, 'sessions':[], 'excluded':[]}
    published = json.loads(research.read_bytes())['indices']
    observations = {}
    for symbol in SECONDARY:
        prices = {day:{'indexClose':close,'marks':{}} for day,close in closes[symbol]}
        for day, iv, provenance in published[symbol].get('atm_iv_history', []):
            prices.setdefault(day, {'marks':{}}).update(atmIv=iv, ivSource=provenance)
        observations[symbol] = prices
    for symbol, family in FAMILIES.items():
        symbol_masters = [m for m in listings if symbol in m['contracts']]
        exchange = 'BSE' if symbol == 'SENSEX' else 'NSE'
        for start, end in dhan.windows(START, END):
            path = archive/f'{family}_{start}_{end}.zip'
            if not path.exists():
                continue
            paired = defaultdict(lambda:defaultdict(list))
            for day, ordinal, point in paired_minutes(path, family, start, end):
                paired[day][ordinal].append(point)
            for day, choices in sorted(paired.items()):
                master = next((m for m in reversed(symbol_masters) if m['day'] < day), None)
                units = master['contracts'][symbol] if master else {}
                known = sorted(e for e in (expiry_calendar[family] | set(units)) if e >= day)
                ordinal = next((i for i, e in enumerate(known[:2],1)
                                if (date.fromisoformat(e)-date.fromisoformat(day)).days >= 2), None)
                if not ordinal:
                    continue
                expiry = known[ordinal-1]
                points = choices.get(ordinal, [])
                if not points:
                    continue
                summary = {}
                for clock in ('09:25','15:15'):
                    point = next((p for p in points if p['at'][11:16]==clock), None)
                    if point:
                        cell = point['chain'][0]
                        summary[clock] = [cell[0],cell[1],cell[6]]
                observations[symbol].setdefault(day, {}).update(expiry=expiry, minutes=len(points), marks=summary)
                verified_order = sorted(e for e in units if e >= day)
                lot = units.get(expiry)
                if verified_order[ordinal-1:ordinal] != [expiry] or not lot:
                    manifest['excluded'].append({'symbol':symbol,'date':day,'reason':'Prior exchange report does not confirm the expiry rank and lot size'})
                    continue
                prior = prior_session(closes[symbol], day)
                previous = dict(closes[symbol]).get(prior)
                payload = {'schema':1,'source':'Dhan traded minute close','symbol':symbol,'date':day,'expiry':expiry,
                           'expiryKind':'weekly' if symbol == 'SENSEX' else 'monthly',
                           'lot':lot,'lotSource':master['url'],'lotAsOf':master['day'],'lotSourceSha256':master['sha256'],
                           'hvAsOf':prior,'hv10':realised_vol(closes[symbol],prior,10) if prior else None,
                           'hv30':realised_vol(closes[symbol],prior,30) if prior else None,'previousClose':previous,
                           'rates':rates(day, exchange=exchange),'points':points}
                name = f'{symbol}-{day}.json'
                digest = write(output/name,payload)
                manifest['sessions'].append({'symbol':symbol,'date':day,'file':name,'points':len(points),
                                             'first':points[0]['at'],'last':points[-1]['at'],'sha256':digest,
                                             'source':'Dhan traded minute close'})
            print(path.name, len(paired), flush=True)
    write(output/'manifest.json',manifest)
    write(output/'historical-prices.json', observations)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ('archive','masters','research','output'):
        parser.add_argument('--'+key, type=Path, required=True)
    args = parser.parse_args()
    build(args.archive,args.masters,args.research,args.output)
