"""Timestamped evidence stays distinct from LTP and from Google order books."""
from datetime import datetime, timedelta
import gzip
import json

import pytest

from scripts import snapshot_books as b
from scripts import reconcile_snapshots as r

DAY = '2026-12-15'
START = datetime.fromisoformat(DAY+'T09:15:00+05:30')
T = r.minute(START)
EXPIRY = '2026-12-29'
FUT = 'NSE_FO|98'
S = 'FINNIFTY'
U = r.KEYS[S]
OPTIONS = [['NSE_FO|1','CE',EXPIRY,100],['NSE_FO|2','PE',EXPIRY,100]]
GRID = {(100, kind): k for k, kind, *_ in OPTIONS}
REFERENCE = [[U,'INDEX',None,None],[b.VIX,'VIX',None,None],[FUT,'FUT',EXPIRY,None]]


def build(contracts, label, *, last=1, at=T+230, stamp=T+300, count=None):
    quotes = {k:dict(instrument_token=k,timestamp=at,last_trade_time=T-1000000,
                     last_price=last if kind == 'FUT' else 1,
                     depth={} if kind in ('INDEX','VIX') or not last else dict(
                         buy=[dict(price=2,quantity=10)],sell=[dict(price=3,quantity=15)]))
              for k, kind, *_ in contracts}
    size = len(quotes)
    packed = dict(contracts=contracts,quotes=quotes,batches=[[T+100,T+200,size,stamp]])
    recent = size if count is None else count
    return dict(symbol=S,minute=T,label=label,requested_ms=T+100,received_ms=T+200,expected=size,
                received=size,fresh=recent,usable=recent if label==EXPIRY else int(bool(last and recent)),
                body=gzip.compress(json.dumps(packed).encode()).hex())


def unpack(row):
    return b.decode(row, S, U, GRID, {EXPIRY:FUT})


def test_late_quote_uses_real_validation_time():
    entry=unpack(build(OPTIONS,EXPIRY))
    assert entry['complete'] and entry['available_ms']==T+300 and entry['received_ms']==T+200
    assert len(entry['two_sided_keys'])==2 and entry['quotes']['NSE_FO|1']['last_trade_time']<T
    for at in (T-1,T+301,T+3000):
        stale=unpack(build(OPTIONS,EXPIRY,at=at,count=0))
        assert not stale['complete'] and not stale['fresh_keys'] and not stale['two_sided_keys']
    # Rejection is required even when a bad producer claims fresh quotes.
    with pytest.raises(ValueError):
        unpack(build(OPTIONS,EXPIRY,at=T+601,stamp=T+800))
    with pytest.raises(ValueError):
        unpack(build(OPTIONS,EXPIRY,stamp=T+60000))


def test_zero_future_is_preserved_and_never_priced():
    info=unpack(build(REFERENCE,'reference',last=0))
    assert info['complete'] and info['unpriced_futures']==[EXPIRY]
    assert info['quotes'][FUT]['last_price']==0 and not info['two_sided_keys']
    for alt in ([FUT,'FUT','2027-01-25',None],['NSE_FO|1','FUT',EXPIRY,None]):
        with pytest.raises(ValueError):
            unpack(build(REFERENCE[:2]+[alt],'reference'))


def test_contract_identity_and_payload_rejected():
    for alt in (['NSE_FO|2','CE',EXPIRY,100],['NSE_FO|1','CE',EXPIRY,150],
                ['NSE_FO|1','CE','2027-01-25',100]):
        with pytest.raises(ValueError):
            unpack(build([alt,OPTIONS[1]],EXPIRY))
    with pytest.raises(b.ERRORS):
        unpack(dict(build(OPTIONS,EXPIRY), body='abcd'))
    assert not b.two_sided({'last_price':1})
    assert not b.two_sided({'depth':{'buy':[dict(quantity=1,price=3)],'sell':[dict(quantity=1,price=2)]}})


def test_missing_books_only_and_original_priority():
    class DB:
        def read(self, sym, sql, params):
            if 'FROM daily' in sql:
                return [{'data':json.dumps(REFERENCE[2:])}]
            if 'hex(payload)' in sql:
                assert params==[T,EXPIRY]
                return [build(OPTIONS,EXPIRY)]
            return [build(OPTIONS,EXPIRY),build(REFERENCE,'reference')]
    original=b.Original()
    original[T,EXPIRY]=((100,'NSE_FO|1','NSE_FO|2'),True)
    original.grids[T,EXPIRY]=GRID
    original.books.add((T,'reference'))
    original.futures[T]={EXPIRY:FUT}
    def load():
        return b.recover(DB(),S,U,DAY,{T},T+60000,{(T,EXPIRY)},original,[],r.ranges)
    report, rows=load()
    assert report['completeSnapshotMinutes']==1 and report['recoveredQuoteGroups']==1
    assert len(rows)==1 and rows[0]['kind']=='option_books'
    original.books.add((T,EXPIRY))
    assert not load()[1]
    original.books.clear()
    original.books.add((T,'reference'))
    original.grids.clear()
    report, rows=load()
    assert not rows and not report['completeSnapshotMinutes']
    assert report['rejectedQuoteGroups']==1
