"""Contract and provenance checks for Cloudflare-first capture."""
import gzip
import json
from datetime import datetime, timedelta
from hashlib import sha256
from types import SimpleNamespace

import pytest

from scripts import primary_archive as p

DAY = "2026-12-17"
EXP = "2026-12-29"
START = datetime.fromisoformat(DAY+"T15:44:00+05:30")
T = p.a.minute(START)


@pytest.mark.parametrize("offset, accepted", [(505, False), (11999, False), (12000, True),
                                               (50999, True), (51000, False)])
def test_retry_after_unpriced_full_chain(tmp_path, monkeypatch, offset, accepted):
    times = [T, T + 60000]
    head, payload = block("NIFTY", [EXP], times).split(b"\n", 1)
    header = json.loads(head)
    first = header["entries"][0]
    rows = json.loads(gzip.decompress(payload[:first["size"]]))
    rows[0]["call_options"]["option_greeks"]["iv"] = 0
    body = gzip.compress(json.dumps(rows).encode())
    payload = body + payload[first["size"]:]
    first["size"] = header["entries"][1]["offset"] = len(body)
    first["received_ms"] = T + 504
    header["iv"] = [dict(minute=T, requested_ms=T+offset, received_ms=T+offset+1,
                         symbol="NIFTY", expiry=EXP, spot=100, atm=100, call_key="NSE_FO|0",
                         put_key="NSE_FO|1", call_iv=12, put_iv=13, strikes=[[100,12,13]])]

    def supply(day, sym, db, folder):
        name = day + "-NIFTY-1544-test.vl1"
        (folder / name).write_bytes(json.dumps(header).encode() + b"\n" + payload)
        return {"hash": "fixture"}, dict(slots=times, files=[dict(name=name, stats=header["stats"])])

    monkeypatch.setattr(p, "download", supply)
    db = SimpleNamespace(catalogue=lambda *_: [EXP], read=lambda *_: [])
    info, _ = p.build("NIFTY", DAY, [(START, START+timedelta(minutes=1))], T+120000,
                      p.books.Original(), db, SimpleNamespace(store=lambda name, val: name), tmp_path)
    sources = info["atmByExpiry"][EXP]["pairSources"]
    assert sources == ({"D1Receipt": 1, "D1": 1} if accepted else {"D1": 1})
    assert info["missingFrontIV"] == ([] if accepted else ["15:44"])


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
                           dates=dates, cutoff=times[-1], entries=rows, iv=[],
                           stats=dict(expected=len(times), chains=len(times), books=0))).encode()+b"\n"+data


@pytest.mark.parametrize("s", list(p.a.KEYS))
def test_session_without_google_keeps_book_gaps(s, tmp_path, monkeypatch):
    times = [T, T+p.a.MIN]
    file = DAY+"-"+s+"-1544-test.vl1"
    def download(day, sym, db, folder):
        (folder/file).write_bytes(block(s, [EXP], times))
        return {"hash": "h"}, dict(slots=times, files=[dict(name=file, stats=dict(expected=2, chains=2, books=0))])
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
    assert info["atmByExpiry"][EXP] == dict(expected=2, states={"paired": 2},
                                            pairSources={"D1": 2}, unpairedMinutes=p.a.ranges(set()))
    assert info["completeSnapshotMinutes"] == 0
    assert info["missingReferenceMinutes"] and info["missingOptionBookMinutes"]
    assert saved[info["verifiedArchive"]]["minutes"][0][1][EXP]["chain"] == "D1"


@pytest.mark.parametrize("change", [{}, {"shared": True}, {"ownedByMe": False}, {"trashed": True},
                                    {"sha256Checksum": "0"*64}, {"size": "1"}])
def test_identical_private_copies_across_pages_only(tmp_path, monkeypatch, change):
    monkeypatch.setenv("VL_D1_ARCHIVE_FOLDER", "fixture")
    monkeypatch.setattr(p, "existing_archive_token", lambda: "offline")
    raw = json.dumps(dict(day=DAY, symbol="NIFTY", source="Upstox via Cloudflare", files=[])).encode()
    digest = sha256(raw).hexdigest()
    name = f"{DAY}-NIFTY-manifest-{digest}.json"
    item = dict(id="b", name=name, size=str(len(raw)), sha256Checksum=digest, ownedByMe=True,
                shared=False, trashed=False)
    receipt = dict(hash=digest, size=len(raw), name=name)
    state = dict(done=True, receipt=receipt)
    db = SimpleNamespace(read=lambda *_: [{"data": json.dumps(state)}])

    def get(url, params, **kwargs):
        if params.get("alt") == "media":
            assert url.endswith("/a")
            return SimpleNamespace(status_code=200, content=raw)
        page = dict(files=[dict(item, id="a", **change)]) if params["pageToken"] else dict(files=[item], nextPageToken="2")
        return SimpleNamespace(status_code=200, json=lambda: page)

    monkeypatch.setattr(p.requests, "get", get)
    if change:
        with pytest.raises(ValueError):
            p.download(DAY, "NIFTY", db, tmp_path)
    else:
        assert p.download(DAY, "NIFTY", db, tmp_path)[0] == receipt
        calls = []

        def gone(url, params, **kwargs):
            if params.get("alt") != "media":
                return get(url, params, **kwargs)
            calls.append(url.rsplit("/", 1)[-1])
            return SimpleNamespace(status_code=404 if calls[-1] == "a" else 200, content=raw)

        monkeypatch.setattr(p.requests, "get", gone)
        assert p.download(DAY, "NIFTY", db, tmp_path)[0] == receipt
        assert calls == ["a", "b"]


@pytest.mark.parametrize("keyed", [True, False])
def test_unpack_verifies_keyed_receipt_and_real_entry_groups(keyed):
    times = [T, T+p.a.MIN]
    header, payload = block("NIFTY", [EXP], times).split(b"\n", 1)
    doc = json.loads(header)
    for books in (0, 2):
        stats = doc["stats"] = dict(expected=2, chains=2, books=books)
        raw = json.dumps(doc).encode() + b"\n" + payload
        receipt = dict(stats=stats)
        if keyed:
            receipt["k2"] = p.key_proof(times, times[-1], [EXP], stats)
        args = (raw, "NIFTY", DAY, [EXP], times[-1], times, receipt)
        if books:
            with pytest.raises(ValueError):
                p.unpack(*args)
        else:
            assert len(p.unpack(*args)) == 2


def test_legacy_receipt_must_match_header_even_if_keys_are_present():
    raw = block("NIFTY", [EXP], [T])
    args = (raw, "NIFTY", DAY, [EXP], T, [T])
    with pytest.raises(ValueError):
        p.unpack(*args, {"stats": dict(expected=1, chains=1, books=0, full=1)})


def test_wrong_day_or_times_rejected():
    raw = block("SENSEX", [EXP], [T])
    with pytest.raises(ValueError):
        p.unpack(raw, "NIFTY", DAY, [EXP], T, [T])
    with pytest.raises(ValueError):
        p.unpack(raw, "SENSEX", DAY, [EXP], T, [T+60000])
    with pytest.raises(ValueError):
        p.unpack(raw[:-1], "SENSEX", DAY, [EXP], T, [T])


def test_missing_front_is_counted_without_rewriting_export(tmp_path, monkeypatch):
    times = [T, T+p.a.MIN]
    name = DAY+"-NIFTY-1544-test.vl1"
    def download(day, sym, db, folder):
        (folder/name).write_bytes(block(sym, [EXP], times))
        return {"size": 3}, dict(slots=times, files=[dict(name=name, size=123, stats=dict(expected=2, chains=2, books=0))])
    monkeypatch.setattr(p, "download", download)
    db = SimpleNamespace(catalogue=lambda *_: [EXP], read=lambda *_: [])
    native = p.books.Original()
    native.spec = {"2026-12-22": 65}
    info, _ = p.build("NIFTY", DAY, [(START, START+timedelta(minutes=1))], T+2*p.a.MIN, native, db,
                      SimpleNamespace(store=lambda n, data: n), tmp_path)
    assert info["frontAvailable"] == 0 and info["cloudChains"] == 2
    assert info["atmByExpiry"][EXP]["pairSources"] == {"D1": 2}
    q = info["atmByExpiry"]["2026-12-22"]
    assert q["expected"] == sum(q["states"].values()) == 2
    assert q["pairSources"] == {} and q["unpairedMinutes"] == p.a.ranges({T, T+p.a.MIN})
    assert info["catalogueOmissions"] == ["2026-12-22"] and info["exportBytes"] == 126


def test_headroom_warns_before_exhaustion_and_handles_missing_quota(tmp_path, monkeypatch):
    from scripts import archive_capacity as storage
    from unittest.mock import Mock
    service = Mock()
    result = service.about.return_value.get.return_value.execute
    report = {"day": DAY, "indices": {s: {"exportBytes": 100} for s in p.a.KEYS}}
    for g in p.a.GROUPS:
        (tmp_path/g).mkdir()
        (tmp_path/g/"original.json.gz").write_bytes(b"x"*50)
    (tmp_path/(DAY+"-pack.json.gz")).write_bytes(b"x"*10)
    db = SimpleNamespace(sizes={k: 100 for s in p.a.KEYS for k in (s, "EOD_"+s)},
                         read=lambda *_: [{"chains": T, "books": T, "sealedChains": T, "sealedBooks": T}])
    monkeypatch.setattr(storage, "measure", lambda *_: (1000, 2000))
    monkeypatch.setattr(storage, "previous", lambda *_: {"day": "2026-12-16", "driveUsageBytes": 1})
    def check():
        return p.a.capacity(report, tmp_path, service, db, object())
    result.return_value = {"storageQuota": {"limit": "298901", "usage": "1"}}
    assert check() == [] and report["capacity"]["driveSessionsLeft"] == 490
    result.return_value["storageQuota"]["usage"] = "2"
    assert "below 245" in check()[0]
    result.side_effect = RuntimeError("private failure")
    db.sizes["SENSEX"] = 499_900_000
    warnings = check()
    assert len(warnings) == 2 and "unverified" in warnings[0] and "SENSEX" in warnings[1]
    assert "private" not in str(warnings)


def test_recorded_atm_rejects_order_dependent_or_unbracketed_spots():
    def row(k):
        return dict(underlying_key=p.a.KEYS["NIFTY"], expiry=EXP, strike_price=k, underlying_spot_price=25025,
                    **{s: dict(instrument_key="NSE_FO|"+str(k+i), market_data={}, option_greeks=dict(iv=13))
                       for i, s in enumerate(p.a.SIDES)})
    rows = [row(25000), row(25050)]
    read = lambda: p.a.recorded_atm("NIFTY", EXP, rows)
    assert read()["strike_price"] == 25000
    rows.reverse()
    assert read()["strike_price"] == 25000
    rows[0]["underlying_spot_price"] += 1
    assert read() is None
    rows.reverse()
    assert read() is None
    rows.pop()
    assert read() is None


@pytest.mark.parametrize("call,put,result", [
    (0, 10, "putOnly"), (12, 0, "callOnly"), (None, 0, "neither"), (12, 10, "paired"),
])
def test_next_expiry_does_not_pair_across_minutes(call, put, result):
    node = {"strike_price": 100, "call_options": {"option_greeks": {"iv": call}},
            "put_options": {"option_greeks": {"iv": put}}}
    rec = {"data": [node], "retrieved_at": p.stamp(T)}
    ident = (100, "ce", "pe")
    assert p.next_quality(rec, ident, p.observation(rec, ident), None, T) == result


def test_next_missing_is_not_an_unquoted_leg_or_a_clock_failure():
    def classify(raw):
        return p.next_quality(None, None, None, raw, T)
    good = {"minute": T, "requested_ms": T, "received_ms": T + 59999}
    assert classify(None) == "missingChain"
    assert classify(good) == "invalidChain"
    assert classify(dict(good, received_ms=T + 60000)) == "invalidClock"
    assert classify(dict(good, requested_ms=T - 1)) == "invalidClock"
    assert classify(dict(good, minute=T - 60000)) == "invalidClock"
    assert p.next_quality(None, None, [T, 100, 17], None, T) == "paired"
