"""Contract and provenance checks for Cloudflare-first capture."""
import gzip
import json
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from scripts import primary_archive as p

DAY = "2026-12-17"
EXP = "2026-12-29"
START = datetime.fromisoformat(DAY+"T15:44:00+05:30")
T = p.a.minute(START)


def test_precedence_and_rollback(monkeypatch):
    good, bad = ((100, "ce", "pe"), True), ((125, "c", "p"), False)
    assert p.choose(good, good) == "D1"
    assert p.choose(bad, good) == "Google"
    assert p.choose(bad, bad) == "D1"
    assert p.choose(None, good) == "Google"
    assert p.choose(None, None) is None
    monkeypatch.setenv("VL_CAPTURE_SOURCE", "google")
    assert not p.enabled(DAY)
    monkeypatch.setenv("VL_CAPTURE_SOURCE", "cloudflare")
    assert p.enabled(DAY) and not p.enabled("2026-12-16")


def block(s, dates, times):
    pref = "BSE_FO|" if s == "SENSEX" else "NSE_FO|"
    data = b""
    rows = []
    for t in times:
        rec = dict(underlying_key=p.a.KEYS[s], expiry=EXP, strike_price=100, underlying_spot_price=100,
                   **{side: dict(instrument_key=pref+str(i), market_data={}, option_greeks=dict(iv=12+i))
                      for i, side in enumerate(p.a.SIDES)})
        payload = gzip.compress(json.dumps([rec]).encode())
        rows.append(dict(kind="chain", symbol=s, minute=t, expiry=EXP, requested_ms=t+200, received_ms=t+500,
                         offset=len(data), size=len(payload)))
        data += payload
    return json.dumps(dict(schema=1, symbol=s, day=DAY, broker="Upstox", via="Cloudflare", times=times,
                           dates=dates, cutoff=times[-1], entries=rows, iv=[])).encode()+b"\n"+data


@pytest.mark.parametrize("s", list(p.a.KEYS))
def test_session_without_google_keeps_book_gaps(s, tmp_path, monkeypatch):
    times = [T, T+p.a.MIN]
    file = DAY+"-"+s+"-1544-test.vl1"
    def download(day, sym, db, folder):
        (folder/file).write_bytes(block(s, [EXP], times))
        return {"hash": "h"}, dict(slots=times, files=[dict(name=file, stats=dict(expected=2))])
    monkeypatch.setattr(p, "download", download)
    db = SimpleNamespace(catalogue=lambda *_: [EXP], read=lambda *_: [])
    saved = {}
    def save(name, value):
        saved[name] = value
        return name
    native = p.books.Original()
    info, _ = p.build(s, DAY, [(START, START+timedelta(minutes=1))], T+2*p.a.MIN, native, db,
                      SimpleNamespace(store=save), tmp_path)
    assert info["frontAvailable"] == info["cloudChains"] == 2
    assert info["completeSnapshotMinutes"] == 0
    assert info["missingReferenceMinutes"] and info["missingOptionBookMinutes"]
    assert saved[info["verifiedArchive"]]["minutes"][0][1][EXP]["chain"] == "D1"


def test_wrong_day_or_times_rejected():
    raw = block("SENSEX", [EXP], [T])
    with pytest.raises(ValueError):
        p.unpack(raw, "NIFTY", DAY, [EXP], T, [T])
    with pytest.raises(ValueError):
        p.unpack(raw, "SENSEX", DAY, [EXP], T, [T+60000])
    with pytest.raises(ValueError):
        p.unpack(raw[:-1], "SENSEX", DAY, [EXP], T, [T])
