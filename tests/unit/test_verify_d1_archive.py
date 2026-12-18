import gzip
from hashlib import sha256
import json

import pytest

from scripts.verify_d1_archive import verify


def fixture(root, defect=None):
    minute = 1797479100000
    name = "2026-12-17-NIFTY-"
    expiry = "2026-12-22"
    meta = dict(symbol="NIFTY", minute=minute, requested_ms=minute + 1, received_ms=minute + 2)
    stats = dict(expected=1, chains=1, books=1, front=1, full=1, missing=[])
    c, p = 'NSE_FO|100', 'NSE_FO|101'
    spot = 'NSE_INDEX|Nifty 50'
    vix = 'NSE_INDEX|India VIX'
    fut = 'NSE_FO|102'
    rows = [dict(expiry=expiry, underlying_key=spot, underlying_spot_price=100, strike_price=100,
                 call_options=dict(instrument_key=c), put_options=dict(instrument_key=p))]
    iv = dict(**meta, expiry=expiry, spot=100, atm=100, call_key=c, put_key=p,
              call_iv=15, put_iv=16, strikes=[[100, 15, 16]])
    if defect in ('missing_iv', 'honest_gap'):
        iv['put_iv'] = iv['strikes'][0][2] = None
    if defect == 'honest_gap':
        stats.update(front=0, full=0, missing=[['0915', True, False, False]])
    if defect == 'wrong_key':
        iv['put_key'] = 'NSE_FO|103'
    entries = []
    payload = bytearray()

    def add(record, **fields):
        part = gzip.compress(json.dumps(record).encode())
        entries.append(dict(**meta, offset=len(payload), size=len(part), **fields))
        payload.extend(part)

    def book(label, contracts):
        n = len(contracts)
        add(dict(quotes={}, batches=[[minute+1, minute+2, n]], contracts=contracts), kind='book', label=label,
            expected=n, received=int(defect == 'false_depth'), fresh=0, usable=0)

    if defect != 'empty':
        add(rows, kind='chain', expiry=expiry if defect != 'mismatch' else '2026-12-19')
        book(expiry, [[c, "CE", expiry, 100], [p, "PE", expiry, 100]])
        if defect != 'no_reference':
            book('reference', [[spot, 'INDEX', None, None], [vix, 'VIX', None, None], [fut, 'FUT', expiry, None]])
        if defect == 'duplicate':
            add(rows, kind='chain', expiry=expiry)
    header = dict(schema=1, symbol="NIFTY", day="2026-12-17", broker="Upstox", via="Cloudflare",
                  cutoff=minute, dates=[expiry], times=[minute], entries=entries, stats=stats,
                  iv=[iv, iv] if defect == 'duplicate_iv' else [iv])
    data = json.dumps(header).encode() + b"\n" + payload
    digest = sha256(data).hexdigest()
    chunk = root / (name + "0915-" + digest + ".vl1")
    chunk.write_bytes(data)
    slots = [minute, minute + 60000] if defect == 'extra_minute' else [minute]
    manifest = dict(source="Upstox via Cloudflare", symbol="NIFTY", day="2026-12-17", slots=slots,
                    files=[dict(name=chunk.name, hash=digest, size=len(data), stats=stats)])
    raw = json.dumps(manifest).encode()
    path = root / (name + "manifest-" + sha256(raw).hexdigest() + ".json")
    path.write_bytes(raw)
    return path, chunk


def test_private_d1_archive_verification(tmp_path):
    manifest, chunk = fixture(tmp_path)
    result = verify(manifest)
    assert result["slots"] == result["paired"] == result["full"] == 1
    assert result["members"] == 3 and not result["receipt_matched"]
    assert result["option_depth"] == dict(expected=2, received=0, fresh=0, usable=0,
                                         complete_groups=0, unlinked_groups=0)
    assert verify(manifest, sha256(manifest.read_bytes()).hexdigest())["receipt_matched"]
    with pytest.raises(ValueError):
        verify(manifest, "0" * 64)
    chunk.write_bytes(chunk.read_bytes()[:-1])
    with pytest.raises(ValueError):
        verify(manifest)


def test_missing_side_is_an_honest_gap(tmp_path):
    manifest, _ = fixture(tmp_path, 'honest_gap')
    result = verify(manifest)
    assert result['paired'] == result['full'] == 0


@pytest.mark.parametrize("defect", ["extra_minute", "mismatch", "missing_iv", "wrong_key", "empty",
                                    "no_reference", "duplicate", "duplicate_iv", "false_depth"])
def test_valid_hashes_cannot_hide_bad_members(tmp_path, defect):
    manifest, _ = fixture(tmp_path, defect)
    with pytest.raises(ValueError):
        verify(manifest)
