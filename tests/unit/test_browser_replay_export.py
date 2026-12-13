"""Recorded provenance and Python/browser charge-model parity."""
import gzip
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from scripts import build_replay_data as exporter
from volatility_lab.backtest.broker_charges import charge, rates


def test_option_events_must_belong_to_the_same_price_and_leg():
    now = 1796350000000
    md = {'ltp':100, 'bid_price':99, 'ask_price':101, 'bid_qty':3, 'ask_qty':4,
          'quote_source':'Upstox /v2/market-quote/quotes', 'quote_timestamp':str(now)}
    leg = {'instrument_key':'NSE_FO|12', 'market_data':md}
    def evidence(px, traded):
        return exporter.option_evidence(leg, {'NSE_FO|12':{'last_price':px, 'last_trade_time':traded}}, now)
    assert evidence(100,str(now-1000)) == [now-1000,now,99,101,3,4]
    assert evidence(100,str(now+1))[0] is None
    assert evidence(101,str(now))[0] is None
    md['last_trade_time'] = str(now-1000)
    assert evidence(101,str(now))[0] is None
    md['ask_price']=99
    assert evidence(100,str(now-1000)) == [now-1000]
    assert exporter.option_evidence(leg,{},now)==[now-1000]
    assert exporter.option_evidence({'market_data':md},{},now) is None


def test_export_keeps_missing_iv_and_prior_close_only(tmp_path, monkeypatch):
    day = '2026-11-18'
    stamp = day + 'T09:20:00+05:30'
    record = {'label': 'NIFTY|2026-11-23', 'retrieved_at': stamp, 'data': [{
        'strike_price': 25000, 'underlying_spot_price': 25001,
        'call_options': {'instrument_key': 'NSE_FO|12',
                         'market_data': {'quote_source': 'Upstox /v2/market-quote/quotes', 'ltp': 100, 'bid_price': 99, 'ask_price': 101,
                                        'bid_qty': 100, 'ask_qty': 100, 'quote_timestamp': stamp, 'oi': 10}},
        'put_options': {'instrument_key': 'NSE_FO|13',
                        'market_data': {'quote_source': 'Upstox /v2/market-quote/quotes', 'ltp': 90, 'bid_price': 89, 'ask_price': 91,
                                       'bid_qty': 100, 'ask_qty': 100, 'quote_timestamp': day+'T09:10:00+05:30'}},
    }]}
    record['data'].append(dict(record['data'][0], strike_price=25125))
    document = {'provider': 'Upstox', 'status': 'complete', 'retrieved_at': stamp, 'records': [
        record, dict(record, label='NIFTY|2026-11-18'),
    ]}
    document['catalogue'] = {'day': day, 'indices': {'NIFTY': {
        'option_lot_sizes': {day: 65, '2026-11-23': 65},
    }}}
    source = tmp_path / '2026-11-18_snapshot_092000_complete.json.gz'
    source.write_bytes(gzip.compress(json.dumps(document).encode()))
    broken = tmp_path / 'broken.json.gz'
    broken.write_bytes(b'not a capture')
    monkeypatch.setattr(exporter, 'session_files', lambda *_: {day: [str(source), str(source), str(broken)]})
    monkeypatch.setattr(exporter, 'load_closes', lambda _: [('2026-11-17', 24900), (day, 99999)])
    output = tmp_path/'public'
    exporter.build(tmp_path, output)
    manifest = json.loads((output/'manifest.json').read_text())
    assert len(manifest['sessions']) == 1
    item = manifest['sessions'][0]
    raw = (output/item['file']).read_bytes()
    assert item['sha256'] == hashlib.sha256(raw).hexdigest()
    saved = json.loads(raw)
    assert saved['expiry'] == '2026-11-23'
    expiry_day = saved['otherExpiries'][day]
    assert expiry_day['date'] == expiry_day['expiry'] == day
    assert expiry_day['points'][0]['chain'] == saved['points'][0]['chain']
    assert saved['hvAsOf'] == '2026-11-17'
    assert saved['previousClose'] == 24900
    assert saved['hv10'] is None and saved['hv30'] is None
    assert len(saved['points']) == 1  # duplicate timestamps do not duplicate trades
    point = saved['points'][0]
    assert [c[0] for c in point['chain']] == [25000, 25125]  # A custom offset stays available.
    assert point['source'] == source.name
    assert point['rr25'] is None and point['bf25'] is None
    assert point['chain'][0][2] is None  # never infer historical IV
    assert point['chain'][0][5] == 2  # verified fresh call spread
    assert point['chain'][0][10] is None  # stale put book cannot pass a spread bound
    assert manifest['excluded'] == [{'date': day, 'unreadableCaptures': 1}]


@pytest.mark.parametrize("legacy", [True, False])
def test_secondary_trade_uses_matched_full_quote_and_preserves_original_chain(tmp_path, legacy):
    day, expiry = "2026-12-11", "2026-12-17"
    stamp = day + "T11:30:00+05:30"
    now = exporter.event_millis(stamp)
    call = {"instrument_key": "BSE_FO|12", "chain_market_data": {"ltp": 97},
            "market_data": {"ltp": 97 if legacy else 101, "quote_timestamp": now - 1,
                            "quote_source": "Upstox /v2/market-quote/quotes", "bid_price": 100,
                            "ask_price": 102, "bid_qty": 25, "ask_qty": 25}}
    if not legacy:
        call["market_data"]["last_trade_time"] = now - 1000
    put = {"instrument_key": "BSE_FO|13", "market_data": {"ltp": 92}}
    quotes = {"call": {"instrument_token": "BSE_FO|12", "last_price": 101,
                       "last_trade_time": now - 1000, "timestamp": now - 1},
              "put": {"instrument_token": "BSE_FO|13", "last_price": 85,
                      "last_trade_time": now - 125000, "timestamp": now - 1}}
    data = [{"expiry": expiry, "strike_price": 83000, "underlying_spot_price": 83001,
             "underlying_key": "BSE_INDEX|SENSEX", "call_options": call, "put_options": put}]
    doc = {"provider": "Upstox", "status": "complete", "feed": "index-pilot", "retrieved_at": stamp,
           "catalogue": {"day": day, "indices": {"SENSEX": {"contracts": {expiry: {"lot_size": 20}}}}},
           "records": [{"label": "SENSEX|" + expiry, "retrieved_at": stamp, "data": data},
                       {"label": "quotes", "retrieved_at": stamp, "data": quotes}]}
    path = tmp_path / f"{day}_snapshot_113000_complete.json.gz"
    path.write_bytes(gzip.compress(json.dumps(doc).encode()))
    exporter.build(tmp_path, tmp_path / "out", symbols=["SENSEX"], closes={"SENSEX": []})
    point = json.loads((tmp_path / "out" / f"SENSEX-{day}.json").read_bytes())["points"][0]
    assert point["chain"][0][1] == 101 and point["chain"][0][6] == 92
    assert point["chainLtp"] == {"83000": [97, 92]}
    assert point["quoteEvidence"]["83000"] == [[now - 1000, now - 1, 100, 102, 25, 25], None]


@pytest.mark.parametrize("receipt", [None, "missing", "early", "late"])
def test_raw_quote_cannot_borrow_final_packet_time(receipt):
    now = 1796350000000
    key = "BSE_FO|12"
    full = {"label": "quotes", "data": {"q": {"instrument_token": key, "last_price": 101,
            "last_trade_time": now - 100, "timestamp": now - 1}}}
    if receipt != "missing":
        full["retrieved_at"] = {"early": now - 2, "late": now + 1, None: None}[receipt]
    leg = {"instrument_key": key, "market_data": {"ltp": 99, "quote_timestamp": now - 1,
           "quote_source": "Upstox /v2/market-quote/quotes", "bid_price": 100,
           "ask_price": 102, "bid_qty": 25, "ask_qty": 25}}
    assert exporter.replay_leg(leg, exporter.unique_quotes([full]), now, secondary=True) == (99, None, 99)


def test_secondary_no_trade_upgrade_for_conflict_or_impossible_event_order():
    now = 1796350000000
    key = "BSE_FO|12"
    leg = {"instrument_key": key, "market_data": {"ltp": 97}}
    quote = {"instrument_token": key, "timestamp": now, "last_trade_time": now - 1, "last_price": 101}
    duplicated = exporter.unique_quotes([{"label": "quotes", "data": {"a": quote, "b": dict(quote, last_price=97)}}])
    for quotes in (duplicated, {key: dict(quote, timestamp=now - 2)}, {key: dict(quote, timestamp=now + 1)},
                   {key: dict(quote, instrument_token="BSE_FO|13")}, {key: dict(quote, last_trade_time=None)}):
        assert exporter.replay_leg(leg, quotes, now, secondary=True) == (97, None, 97)
    assert exporter.replay_leg(leg, {key: quote}, now, secondary=False) == (97, None, 97)
    assert leg["market_data"] == {"ltp": 97}


@pytest.mark.skipif(not shutil.which('node'), reason='Node is needed for browser/Python parity')
def test_browser_charges_match_dated_python_model():
    root = Path(__file__).resolve().parents[2]
    cases = [{'day': day, 'price': price, 'quantity': quantity, 'buy': buy, 'rates': rates(day)}
             for day in ['2025-01-02', '2026-03-10', '2026-11-18']
             for price in [12.5, 320] for quantity in [65, 130] for buy in [True, False]]
    script = """
const fs=require('fs'), vm=require('vm'), ctx={};
vm.runInNewContext(fs.readFileSync('archive/backtest/backtest-replay.js','utf8'),ctx);
const cases=JSON.parse(fs.readFileSync(0,'utf8'));
console.log(JSON.stringify(cases.map(c=>ctx.RecordedReplay.fees(c.price,c.quantity,c.buy,c.rates))));
"""
    result = subprocess.run(['node', '-e', script], cwd=root, input=json.dumps(cases),
                            capture_output=True, text=True, check=True, timeout=20)
    actual = json.loads(result.stdout)
    for case, value in zip(cases, actual):
        expected = sum(charge(case['day'], 'options', case['price'], case['quantity'],
                             'buy' if case['buy'] else 'sell').values())
        assert value == pytest.approx(expected)


def test_secondary_contract_and_option_fee():
    from volatility_lab.backtest.contract_units import contract_units

    catalogue = {'day':'2026-12-04','indices':{'SENSEX':{'contracts':{'2026-12-10':{'lot_size':20}}}}}
    assert contract_units('SENSEX', '2026-12-10', '2026-12-04', catalogue)[0] == 20
    assert contract_units('SENSEX', '2026-12-17', '2026-12-04', catalogue)[0] is None
    assert contract_units('SENSEX', '2026-12-10', '2026-12-03', catalogue)[0] is None
    for day in ('2025-12-04','2026-12-04'):
        fees = charge(day, 'options', 100, 20, 'sell', exchange='BSE')
        assert fees['Exchange'] + fees['IPFT'] == pytest.approx(2000 * .000325)
        assert fees['GST'] == pytest.approx(.18 * (20 + fees['Exchange'] + fees['IPFT']))


def test_expiry_day_replay_stops_at_contract_cutoff(tmp_path, monkeypatch):
    day, later = '2026-12-08', '2026-12-15'
    for clock in ('15:29:59', '15:30:00', '15:34:00'):
        records = [{'label': 'NIFTY|' + expiry, 'data': [{'strike_price': 25000, 'underlying_spot_price': 25000,
                    'call_options': {'market_data': {'ltp': 100}}}]} for expiry in (day, later)]
        snapshot = {'provider': 'Upstox', 'status': 'complete', 'retrieved_at': day+'T'+clock+'+05:30',
                    'records': records}
        path = tmp_path / f"{day}_snapshot_{clock.replace(':', '')}_complete.json.gz"
        path.write_bytes(gzip.compress(json.dumps(snapshot).encode()))
    monkeypatch.setattr(exporter, 'archive_lot_size', lambda *args: 65)
    exporter.build(tmp_path, tmp_path/'out', symbols=['NIFTY'], closes={'NIFTY': []})
    saved = json.loads((tmp_path/'out'/f'NIFTY-{day}.json').read_bytes())
    assert saved['expiry'] == later and len(saved['points']) == 3
    assert [r['at'][11:19] for r in saved['otherExpiries'][day]['points']] == ['15:29:59']


def test_dhan_minutes_require_trades_and_an_observed_atm_strike():
    from scripts.build_dhan_backtest_archive import traded_leg

    sample = {key:[value] for key,value in dict(strike=100,spot=101,close=3,low=2,high=4,
                                                volume=10,iv=None,oi=0).items()}
    assert traded_leg(sample,0,10) == (100,101,3,None,0)
    assert traded_leg(dict(sample,strike=[110]),0,10) is None
    assert traded_leg(dict(sample,volume=[0]),0,10) is None
    assert traded_leg(dict(sample,close=[5]),0,10) is None
