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
def test_recovery_keeps_expiry_and_identity(symbol, full):
    for expiry in (DAY, NEXT):
        data = backup(symbol, expiry, full)
        row, = ro.observations(DAY, symbol, data)
        assert row[0] == expiry and row[1] == T + 504 and row[3] == 14
        expected = [100] + [chain(symbol, expiry)[0][k]["instrument_key"] for k in r.SIDES]
        assert list(row[2]) == expected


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
