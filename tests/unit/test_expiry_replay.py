"""End-to-end replay boundaries without contacting Drive or a broker."""
import copy
import json
from pathlib import Path

import pytest

from scripts import expiry_replay as replay

DOCS = Path(__file__).resolve().parents[2] / "docs"


@pytest.fixture(scope="module")
def sessions():
    return json.loads((DOCS / replay.NAME).read_bytes())


def test_seeds_verified_and_bounded(sessions):
    assert set(sessions) == replay.SYMS
    assert (DOCS/replay.NAME).stat().st_size < replay.LIMIT
    for sym, counts in {"NIFTY": 357, "BANKNIFTY": 365, "SENSEX": 367,
                        "FINNIFTY": 339, "MIDCPNIFTY": 366}.items():
        day = "2026-12-24" if sym == "SENSEX" else "2026-12-29"
        packet = replay.validate(sessions[sym], sym, day)
        assert len(packet["rows"]) == 375
        assert sum(bool(r[7] and r[8]) for r in packet["rows"]) == counts
        assert packet["rates"][0][0] <= packet["start"]


def test_identity_clock_or_private_fields_rejected(sessions):
    p = copy.deepcopy(sessions["NIFTY"])
    p["rows"] = p["rows"][:2]
    for change in (dict(symbol="BANKNIFTY"), dict(future=None), dict(extra="private"),
                   dict(rows=p["rows"]*2), dict(rates=[[p["end"], .06]])):
        with pytest.raises(ValueError):
            replay.validate(dict(p, **change), "NIFTY", p["day"])
    p["rows"][0][10][0][2] = "BSE_FO|12345"
    with pytest.raises(ValueError):
        replay.validate(p, "NIFTY", p["day"])


def test_daily_packet_uses_linked_archive_and_rolls_only_after_close(tmp_path, sessions):
    docs = tmp_path/"docs"
    docs.mkdir()
    packet = copy.deepcopy(sessions["SENSEX"])
    day = "2026-12-31"
    shift = 7*86400000
    packet.update(day=day, rates=[], start=packet["start"]+shift, end=packet["end"]+shift)
    packet["rows"] = packet["rows"][:2]
    for r in packet["rows"]:
        for index in (0, 1, 2, 5):
            r[index] += shift
        for leg in r[10]:
            if leg[-1] is not None:
                leg[-1] += shift
    report = dict(day=day, indices={"SENSEX": dict(primaryPack="desk", verifiedArchive="verified", atmByExpiry={day:{}})})
    doc = dict(symbol="SENSEX", day=day, archive="other", buyer=packet, schema=1)
    def read(item, label):
        assert item == 42 and label == day+"-SENSEX-desk"
        return doc
    with pytest.raises(ValueError):
        replay.retain(tmp_path, report, {"desk":42}, read)
    doc["archive"] = "verified"
    replay.retain(tmp_path, report, {"desk":42}, read)
    (docs/replay.NAME).write_bytes((DOCS/replay.NAME).read_bytes())
    (docs/"eod-chains.json").write_text('{"rate_observations":[]}')
    replay.publish(docs, tmp_path, {}, packet["end"]-1)
    assert json.loads((docs/replay.NAME).read_bytes()) == sessions
    replay.publish(docs, tmp_path, {}, packet["end"])
    result = json.loads((docs/replay.NAME).read_bytes())
    assert result["NIFTY"] == sessions["NIFTY"]
    assert result["SENSEX"] == packet


def test_projection_no_lookahead_or_ltp_fill():
    t = 1798515900000
    day = "2026-12-29"
    chain = []
    for k in [24900, 24950, 25000, 25050, 25100]:
        def leg(side, strike=k):
            return dict(instrument_key="NSE_FO|"+str(strike*10+side),
                        market_data=dict(ltp=42, volume=100),
                        option_greeks=dict(iv=0 if side==1 else 19, delta=side*.55))
        chain.append(dict(strike_price=k, expiry=day, underlying_spot_price=25000,
                          call_options=leg(1), put_options=leg(-1)))
    stamp = day+"T09:15:34+05:30"
    cash = dict(instrument_token="NSE_INDEX|Nifty 50", last_price=25000, timestamp=stamp)
    records = [dict(label="quotes", retrieved_at=stamp, data={"spot":cash}),
               dict(label="NIFTY|"+day, chain_retrieved_at=stamp, retrieved_at=stamp, data=chain)]
    r = replay.frame(dict(records=records), t, "NIFTY", day, [n["strike_price"] for n in chain], None, set())
    assert r[7:9] == [None,19]
    assert all(leg[9:] == [None]*5 for leg in r[10])
