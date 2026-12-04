"""Merge verified session files and their associated ledger decisions into the public archive."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]


def read(path):
    return json.loads(path.read_bytes())


def write(path, value):
    path.write_bytes(json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()+b'\n')


def merge(target, batch, ledger_path):
    replay = target/'replay'
    manifest = read(replay/'manifest.json')
    ledger = read(target/'ledger.json')
    addition = read(batch/'manifest.json')
    incoming = read(ledger_path)
    existing = {(r['date'],r['symbol']):r for r in manifest['sessions']}
    keys = set()
    for r in addition['sessions']:
        key = r['date'], r['symbol']
        name = f"{r['symbol']}-{r['date']}.json"
        if name != r['file'] or Path(name).name != name or key in keys:
            raise ValueError('Invalid or duplicate session file')
        data = (batch/name).read_bytes()
        payload = json.loads(data)
        if (sha256(data).hexdigest()!=r['sha256'] or (payload['date'],payload['symbol'])!=key or
                len(payload['points'])!=r['points'] or payload['lot']<=0):
            raise ValueError(f'Session verification failed for {name}')
        old = existing.get(key)
        if old and (old['first']<r['first'] or old['last']>r['last'] or old['points']>r['points']):
            raise ValueError(f'Refusing to replace a longer recording for {name}')
        keys.add(key)
    if not keys:
        return
    for row in incoming['rows']:
        if (row['date'],row['sym']) not in keys:
            raise ValueError('Trade has no verified price file')
    meta = ledger['meta']
    symbols = sorted({s for _,s in keys})
    def keep(r):
        return (r['date'],r['sym']) not in keys
    ledger['rows'] = sorted([r for r in ledger['rows'] if keep(r)]+incoming['rows'],
                            key=lambda r:(r['date'],r['sym'],r['strat']))
    for name in ('sessions','skips'):
        meta[name] = sorted([r for r in meta[name] if keep(r)]+incoming['meta'][name],
                            key=lambda r:(r['date'],r['sym'],r.get('strat','')))
    excluded = []
    for row in meta['excluded']:
        affected = [s for s in row.get('symbols',['NIFTY','BANKNIFTY']) if (row['date'],s) not in keys]
        if affected:
            excluded.append(dict(row,symbols=affected))
    for row in incoming['meta']['excluded']:
        affected = [s for s in symbols if (row['date'],s) in keys]
        if affected: excluded.append(dict(row,symbols=affected))
    meta['excluded'] = sorted(excluded,key=lambda r:(r['date'],r['symbols']))
    for row in incoming['meta']['unreadable']:
        if row not in meta['unreadable']: meta['unreadable'].append(row)
    meta['counts'] = {'structures':len(ledger['rows']),'rulePass':sum(r['rulePass'] for r in ledger['rows']),
                      'sessions':len({r['date'] for r in ledger['rows']})}
    meta['chargeModelBasis'] = 'Original rows retain their archived schedule. New rows carry their chargeModel and dated lot_size_source.'
    for r in addition['sessions']:
        shutil.copyfile(batch/r['file'], replay/r['file'])
        existing[r['date'],r['symbol']] = r
    manifest['geometry'].update(addition['geometry'])
    manifest['sessions'] = [existing[key] for key in sorted(existing)]
    for item in addition['excluded']:
        if item not in manifest['excluded']: manifest['excluded'].append(item)
    manifest['source'] = 'Upstox option snapshots and traded one-minute closes from Upstox and Dhan. Each replay holds the original strike and expiry.'
    if (batch/'historical-prices.json').exists():
        shutil.copyfile(batch/'historical-prices.json',target/'historical-prices.json')
    write(target/'ledger.json',ledger)
    write(replay/'manifest.json',manifest)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('replay',type=Path)
    parser.add_argument('ledger',type=Path)
    parser.add_argument('--target',type=Path,default=ROOT/'archive/backtest')
    args = parser.parse_args()
    merge(args.target,args.replay,args.ledger)
