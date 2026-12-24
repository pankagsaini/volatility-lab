import copy
from datetime import datetime, timedelta
import gzip
import json

import pytest
from scripts import reconcile_snapshots as r
from scripts.capture_health_issue import reconcile as notify

DAY = '2026-12-15'
NEXT = '2026-12-22'
START = datetime.fromisoformat(DAY+'T09:15:00+05:30')
T = r.minute(START)
PERIOD = [(START, START+timedelta(minutes=1))]
WINDOWS = {'BFO': PERIOD, 'NFO': PERIOD}


def chain(s, e):
    pref = ('BSE' if s == 'SENSEX' else 'NSE') + '_FO|'
    return [dict(expiry=e, underlying_key=r.KEYS[s], strike_price=100, underlying_spot_price=100,
                 **{side: {'instrument_key': pref+str(i), 'market_data': {'oi': 12, 'ltp': 7},
                           'option_greeks': {'iv': 14}} for i, side in enumerate(r.SIDES)})]


def sample(s, t, e, full):
    side = chain(s, e)[0]
    obj = dict(minute=t, requested_ms=t+100, received_ms=t+504, symbol=s, expiry=e)
    if full:
        obj['body'] = gzip.compress(json.dumps([side]).encode()).hex()
    else:
        obj.update(spot=100, atm=100, call_key=side['call_options']['instrument_key'],
                   put_key=side['put_options']['instrument_key'], call_iv=14, put_iv=14,
                   strikes=json.dumps([[100, 14, 14]]))
    return obj


class Fake:
    sizes = {}
    def __init__(self):
        self.calls = []
        self.data = {'chains': {(T, DAY), (T, NEXT)}, 'iv': {(T, NEXT), (T, DAY)}}
        self.saved = {}

    def catalogue(self, s, d):
        return [DAY, NEXT]

    def read(self, *args):
        return []

    def coverage(self, sym, slots):
        return self.data

    def fetch(self, s, wanted, full):
        for t, e in sorted(wanted):
            self.calls.append((s, t, e, full))
            yield sample(s, t, e, full)

    def store(self, label, payload):
        self.saved[label] = copy.deepcopy(payload)
        return label


def test_google_priority_and_same_contract_only():
    db = Fake()
    s = 'NIFTY'
    n = {s: {}}
    doc = dict(provider='Upstox', day=DAY, mode='snapshot', status='complete',
               catalogue=dict(indices={s: {'option_expiries': [DAY, NEXT]}}),
               records=[dict(label=s+'|'+e, chain_retrieved_at=START.isoformat(), data=chain(s, e))
                        for e in [DAY, NEXT]])
    r.scan_google(doc, DAY, 'primary', n)
    before = copy.deepcopy(n)
    _, rows = r.reconcile(s, DAY, PERIOD, T+r.MIN, n[s], db)
    assert not db.calls and not rows and before == n
    n[s][T, DAY] = ((125, 'NSE_FO|0', 'NSE_FO|1'), False)
    report, rows = r.reconcile(s, DAY, PERIOD, T+r.MIN, n[s], db)
    assert not rows and report['missingFrontIV'] == ['09:15']
    n[s][T, DAY] = ((100, 'NSE_FO|0', 'NSE_FO|1'), False)
    report, rows = r.reconcile(s, DAY, PERIOD, T+r.MIN, n[s], db)
    assert report['frontAvailable'] == 1 and rows[0]['reason'] == 'unpriced'
    assert db.calls == [(s, T, DAY, False)] * 2


def test_google_outage_recovery_all_five_and_storage(tmp_path):
    db = Fake()
    db.sizes = {'NIFTY': 351_000_000}
    def source(group, day, path):
        return {s: {} for s in r.GROUPS[group]}, 0
    msgs = r.run(DAY, START+timedelta(hours=1), tmp_path, through='09:15', db=db, archive=db,
                 source=source, windows=WINDOWS)
    assert any('storage' in m for m in msgs)
    assert any('missingReferenceMinutes' in m for m in msgs)
    assert len(db.calls) == 10 and all(c[-1] for c in db.calls)
    for s in r.KEYS:
        report = db.saved[DAY+'-report']['indices'][s]
        assert report['restoredChainMinutes'] == 1 and report['frontAvailable'] == 1
        assert db.saved[DAY+'-'+s]['records'][0]['chain'] == chain(s, DAY)
    with pytest.raises(ValueError):
        r.run(DAY, START, tmp_path, through='09:15', db=db, archive=db, source=source, windows=WINDOWS)


def test_old_receipts_do_not_create_a_chain_or_cover_missing_minutes():
    db = Fake()
    db.data['chains'] = set()
    db.data['iv'] = {(T, DAY)}
    report, rows = r.reconcile('SENSEX', DAY, PERIOD, T+2*r.MIN, {}, db)
    assert report['incompleteChains'] == ['09:15–09:16']
    assert report['missingFrontIV'] == ['09:16']
    assert report['recoveredFrontPairs'] == 1 and rows[0]['kind'] == 'iv'
    assert 'chain' not in rows[0]


def test_reject_wrong_expiry_late_and_corrupt_data():
    row = sample('NIFTY', T, NEXT, True)
    for change in (dict(expiry=DAY), dict(received_ms=T+60000), dict(body='abcd'), dict(symbol='SENSEX')):
        with pytest.raises(r.BAD):
            r.validate({**row, **change}, 'NIFTY', True)


def test_special_windows_and_cutoff():
    start = START.replace(hour=18, minute=0)
    slots, cutoff = r.calendar([(start, start+timedelta(minutes=1)),
                                (start+timedelta(minutes=3), start+timedelta(minutes=4))], r.minute(start)+10*r.MIN)
    assert slots == {r.minute(start)+k*r.MIN for k in (0, 3, 4)}
    assert cutoff == max(slots)
    assert r.calendar([(START, START.replace(hour=15, minute=45))], T+500*r.MIN)[1] == T+375*r.MIN


def test_own_incident():
    sent = []
    def api(method, url, data=None, **kwargs):
        if method == 'GET':
            return [[{'body': '<!-- volatility-lab-capture-health -->'}]]
        sent.append(data)
        return {'number': 1, 'body': data['body'], 'state': 'open', 'assignees': [{'login': 'owner'}]}
    notify('owner/lab', ['coverage'], recovery=True, api=api)
    assert len(sent) == 1 and 'snapshot-recovery.yml' in sent[0]['body']


def test_schedule_delay_and_overnight_catchup():
    from scripts.continuity import snapshot_cutoff
    day = START.replace(hour=16, minute=17)
    assert snapshot_cutoff(day, WINDOWS) is None
    assert snapshot_cutoff(day + timedelta(minutes=5), WINDOWS) == day
    assert snapshot_cutoff(day + timedelta(hours=1), WINDOWS) == day
    assert snapshot_cutoff(day + timedelta(hours=10), WINDOWS) == day
    assert snapshot_cutoff(day + timedelta(hours=10), {}) is None
    late = {'BFO': [(day, day + timedelta(hours=4))]}
    assert snapshot_cutoff(day + timedelta(hours=2), late) is None


def test_raw_unpriced_chain_and_followup_iv_are_distinct():
    class Delayed(Fake):
        def __init__(self, shifted=False, early=False):
            super().__init__()
            self.shifted, self.early = shifted, early

        def fetch(self, s, wanted, full):
            for row in super().fetch(s, wanted, full):
                if row["expiry"] == DAY:
                    if full:
                        data = chain(s, DAY)
                        data[0]["call_options"]["option_greeks"]["iv"] = 0
                        row["body"] = gzip.compress(json.dumps(data).encode()).hex()
                    else:
                        if self.shifted:
                            row["put_key"] = "NSE_FO|1234"
                        if self.early:
                            row.update(requested_ms=T+505, received_ms=T+506)
                        else:
                            row.update(requested_ms=T+12000, received_ms=T+12300)
                yield row

    for db, ok in [(Delayed(), True), (Delayed(shifted=True), False), (Delayed(early=True), False)]:
        report, rows = r.reconcile("FINNIFTY", DAY, PERIOD, T+r.MIN, {}, db)
        assert report["missingFrontIV"] == ([] if ok else ["09:15"])
        assert report["incompleteChains"] == []
        assert report["recoveredChains"] == 2
        pair = [x for x in rows if x["expiry"] == DAY]
        assert pair[0]["kind"] == "chain"
        assert pair[0]["chain"][0]["call_options"]["option_greeks"]["iv"] == 0
        assert len(pair) == 1 + int(ok)
        if ok:
            assert pair[1]["reason"] == "unpriced"
            assert pair[1]["received_ms"] == T+12300
