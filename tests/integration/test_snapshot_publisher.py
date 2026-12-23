import gzip
import json
import re

import pytest
from scripts import publish_snapshot_history as publisher


def test_publish_keeps_missing_broker_leg_and_unobserved_close_null(tmp_path, monkeypatch):
    day, expiry, capture = "2026-11-13", "2026-11-17", "2026-11-13T07:44:47Z"
    raw = {"schema": 1, "provider": "Upstox", "status": "complete", "day": day,
           "mode": "snapshot", "nfo_session_validated": True, "retrieved_at": capture,
           "catalogue": {"indices": {}},
           "records": [{"label": "quotes", "data": {}, "retrieved_at": capture}]}
    for symbol, underlying_key in (("NIFTY", "NSE_INDEX|Nifty 50"), ("BANKNIFTY", "NSE_INDEX|Nifty Bank")):
        raw["catalogue"]["indices"][symbol] = {"futures": [], "option_expiries": [expiry]}
        raw["records"].append({"label": symbol + "|" + expiry, "retrieved_at": capture,
                               "data": [{"underlying_key": underlying_key, "strike_price": 25000, "expiry": expiry, "underlying_spot_price": 25000,
                                         "call_options": {"instrument_key": "NSE_FO|101", "option_greeks": {"iv": 16}}, "put_options": None}]})
    filename = tmp_path / (day + "_snapshot_131447_complete.json.gz")
    filename.write_bytes(gzip.compress(json.dumps(raw).encode()))
    (tmp_path / "docs").mkdir()
    page = tmp_path / "docs/index.html"
    page.write_text('var REAL_HISTORICAL_1Y = {"NIFTY":[],"BANKNIFTY":[]};\nvar marketCatalog = {};\n')
    monkeypatch.setattr(publisher, "ROOT", tmp_path)
    publisher.build(tmp_path, day)
    html = page.read_text()
    history = json.loads(re.search(r"var REAL_HISTORICAL_1Y = (.*);", html)[1])
    catalog = json.loads(re.search(r"var marketCatalog = (.*);", html)[1])
    assert history["NIFTY"][0]["c"] is None and history["NIFTY"][0]["iv"] is None
    opt = catalog["BANKNIFTY"][0]
    assert opt["iv"] is None and opt["pIv"] is None and opt["cIv"] == 16
    assert "intraday" not in opt and "straddleStrike" not in opt
    assert not (tmp_path / "index.html").exists()
    raw["records"][1]["data"][0]["expiry"] = day
    filename.write_bytes(gzip.compress(json.dumps(raw).encode()))
    with pytest.raises(ValueError, match="expiry"):
        publisher.build(tmp_path, day)
    assert page.read_text() == html


@pytest.mark.parametrize("leg", [float("inf"), True, float("nan"), -1, None])
def test_unusable_iv_cannot_become_a_published_average(leg):
    assert publisher.average([16, leg]) is None



def test_fallback_rolls_after_expiry_and_keeps_unmodelled_contracts(tmp_path,monkeypatch):
    day, stamp = '2026-12-29', '2026-12-29T15:30:03+05:30'
    raw = {'schema':1,'provider':'Upstox','mode':'snapshot','status':'complete','day':day,
           'retrieved_at':stamp,'nfo_session_validated':True,'catalogue':{'indices':{}},
           'records':[{'label':'quotes','retrieved_at':stamp,'data':{}}]}
    expiries = [day,'2027-01-05']
    for symbol,key in [('NIFTY','NSE_INDEX|Nifty 50'),('BANKNIFTY','NSE_INDEX|Nifty Bank')]:
        raw['catalogue']['indices'][symbol] = {'option_expiries':expiries,'futures':[]}
        for expiry in expiries:
            leg = {'option_greeks':{'iv':16},'market_data':{'ltp':100}}
            row = dict(underlying_key=key,underlying_spot_price=25000,strike_price=25000,expiry=expiry,
                       call_options=dict(leg,instrument_key="NSE_FO|123"),put_options=dict(leg,instrument_key="NSE_FO|124"))
            raw['records'].append({'label':symbol+'|'+expiry,'data':[row],'retrieved_at':stamp})
    path = tmp_path / (day+'_snapshot_153003_complete.json.gz')
    path.write_bytes(gzip.compress(json.dumps(raw).encode()))
    page = tmp_path/'docs/index.html'
    page.parent.mkdir()
    page.write_text('var REAL_HISTORICAL_1Y = {"NIFTY":[],"BANKNIFTY":[]};\nvar marketCatalog = {};\n')
    monkeypatch.setattr(publisher,'ROOT',tmp_path)
    publisher.build(tmp_path,day)
    saved = page.read_text()
    catalog = json.loads(re.search(r'var marketCatalog = (.*);',saved)[1])
    for symbol in catalog:
        [item] = catalog[symbol]
        assert item['expiry'] == '2027-01-05' and item['iv'] == 16
        assert item['dte'] == pytest.approx(7 - 3 / 86400)
        assert item['strad'] is None  # LTP alone cannot establish a two-sided mark.
    raw['records'][-1]['retrieved_at'] = '2026-12-29T15:30:26+05:30'
    path.write_bytes(gzip.compress(json.dumps(raw).encode()))
    with pytest.raises(ValueError,match='capture window'):
        publisher.build(tmp_path,day)
    assert page.read_text() == saved


def test_anchor_event_cannot_postdate_individual_receipt(tmp_path):
    rec = {'retrieved_at':'2026-12-15T12:00:00+05:30'}
    raw = {'retrieved_at':'2026-12-15T12:01:00+05:30'}
    book = dict(quote_timestamp=rec['retrieved_at'], bid_price=199,ask_price=201,bid_qty=75,ask_qty=75)
    row = dict(expiry='2026-12-15',strike_price=25000,call_options={'market_data':book},
               put_options={'market_data':book})
    assert publisher.anchor_point(row,rec,raw,tmp_path)['strad'] == 400
    book['quote_timestamp'] = '2026-12-15T12:00:45+05:30'
    assert publisher.anchor_point(row,rec,raw,tmp_path)['strad'] is None
