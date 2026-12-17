import copy
import gzip
from hashlib import sha256

import pytest
from scripts import recovered_observations as ro
from scripts import reconcile_snapshots as r
from tests.unit.test_snapshot_recovery import DAY, T, NEXT, sample, chain, Fake, PERIOD


def backup(s, e=DAY, full=False):
    rec = sample(s, T, e, full)
    r.validate(rec, s, full)
    rec['kind'] = 'chain' if full else 'iv'
    doc = dict(day=DAY, schema=2, symbol=s, source='Upstox via Cloudflare', timezone='Asia/Kolkata', records=[rec])
    return dict(day=DAY, through=None, indices={s: dict(privatePack="ok")}), lambda *_: doc


@pytest.mark.parametrize("symbol", list(r.KEYS))
@pytest.mark.parametrize("full", [False, True])
def test_missing_pair(symbol, full):
    window = dict(start=T, end=T+60000)
    points = {}
    data = backup(symbol, full=full)
    assert ro.merge_expiry(DAY, symbol, window, points, {}, data) == 1
    assert points == {T//60000: [T+504, 100, 14]}
    assert ro.merge_expiry(DAY, symbol, window, points, {}, data) == 0
    assert ro.merge_expiry(DAY, symbol, window, {}, {}, backup(symbol, NEXT, full)) == 0
    points = {T//60000: [T+40, 100, None]}
    assert ro.merge_expiry(DAY, symbol, window, points, {}, data) == 0
    ident = [100] + [chain(symbol, DAY)[0][k]["instrument_key"] for k in r.SIDES]
    assert ro.merge_expiry(DAY, symbol, window, points, {(symbol,T//60000): ident}, data) == 1


def test_wrong_hash_timestamp_and_atm():
    b = gzip.compress(b'{}')
    name = 'report-' + sha256(b).hexdigest() + '.json.gz'
    assert ro.verified(b, name, "report") == {}
    with pytest.raises(ValueError):
        ro.verified(b+b'x', name, "report")
    data = backup("NIFTY")
    data[1]()["records"][0]["received_ms"] += 60000
    with pytest.raises(ValueError):
        list(ro.observations(DAY, "NIFTY", data))
    rows = []
    for k in (25450,25500,25600,25650):
        row = copy.deepcopy(chain("NIFTY", DAY)[0])
        row.update(underlying_spot_price=25550, strike_price=k)
        rows.append(row)
    with pytest.raises(ValueError):
        r.inspect_chain("NIFTY", DAY, rows)
    assert r.atm_strike([25450,25500,25600], 25500) == 25500
    db = Fake()
    report, _ = r.reconcile("NIFTY", DAY, PERIOD, T+r.MIN, {}, db)
    assert report["recoveredFrontPairs"] == 1
