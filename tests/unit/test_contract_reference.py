"""Cross-collector identity and partial-archive checks without external IO."""
from copy import deepcopy
from datetime import datetime
import json
from pathlib import Path

import pytest

from scripts import contract_reference as ref, primary_archive as primary, reconcile_snapshots as recovery

DAY = '2026-12-24'
EXP = '2026-12-31'
NEXT = '2027-01-07'
NOW = DAY + 'T10:05:30+05:30'


def test_browser_reloads_changed_option_directory(tmp_path):
    folder = tmp_path/'scripts'
    folder.mkdir()
    page = tmp_path/'index.html'
    page.write_text('<script src="scripts/expiry-chain.js?v=a"></script><script src="scripts/desk-surface.js?v=b"></script>')
    expiry = folder/'expiry-chain.js'
    expiry.write_text('one')
    (folder/'desk-surface.js').write_text('fixed')
    ref.bind_scripts(tmp_path)
    first = page.read_text().split('</script>')
    expiry.write_text('two')
    ref.bind_scripts(tmp_path)
    second = page.read_text().split('</script>')
    assert first[0] != second[0] and first[1] == second[1]
    page.write_text('')
    with pytest.raises(ValueError):
        ref.bind_scripts(tmp_path)


def listed(ex):
    return [dict(underlying_key=k, instrument_type=side, segment=ex+'_FO', strike_price=100,
                 instrument_key=f'{ex}_FO|{i}{j}{n}',
                 expiry=int(datetime.fromisoformat(d+'T23:59:59+05:30').timestamp()*1000))
            for i, k in enumerate(ref.SYMBOLS) if k.startswith(ex+'_')
            for j, d in enumerate([EXP, NEXT]) for n, side in enumerate(['CE','PE'])]


def test_exchange_contract_rejects_a_unique_swap_and_conflicting_catalogue(tmp_path):
    data = ref.directory(DAY, listed)
    token = 'BSE_FO|200'
    ref.verify_leg(data, DAY, token, 'SENSEX', EXP, 100, 'CE')
    for identity in [('SENSEX', NEXT, 100, 'CE'), ('SENSEX', EXP, 101, 'CE'),
                     ('SENSEX', EXP, 100, 'PE'), ('NIFTY', EXP, 100, 'CE')]:
        with pytest.raises(ValueError):
            ref.verify_leg(data, DAY, token, *identity)
    ref.verify_leg(data, '2026-12-22', token, 'NIFTY', EXP, 100, 'CE')
    for invalid in (lambda ex: listed(ex)*2, lambda ex: []):
        with pytest.raises(ValueError):
            ref.directory(DAY, invalid)
    source = tmp_path/'expiry-chain.js'
    source.write_text(ref.MARKER)
    ref.seal(source, data)
    assert token in source.read_text()
    with pytest.raises(ValueError):
        ref.seal(source, data)


def test_retained_closes_require_exact_session_directory_and_verified_seed(tmp_path):
    checkpoint = tmp_path / 'cache.json'
    ids = ref.seed_ids()
    assert len(ids) == 6781 and len({(s, e) for s, e, _, _ in ids.values()}) == 23
    changed = tmp_path / 'changed.json'
    changed.write_bytes(ref.SEED.read_bytes().replace(b'25300', b'25301'))
    with pytest.raises(ValueError, match='initial option listing'):
        ref.seed_ids(changed)
    today = ref.directory('2026-12-28', listed)
    result = ref.carry(today, [DAY, DAY], checkpoint)
    assert result['previous'] == {DAY: ids}
    tomorrow = ref.directory('2026-12-29', listed)
    result = ref.carry(tomorrow, ['2026-12-28', '2026-12-27'], checkpoint)
    assert result['previous'] == {'2026-12-28': today['ids']}
    assert ref.carry(tomorrow, ['2026-12-29'], checkpoint)['previous'] == {}


def test_full_and_compact_recovery_veto_thinned_atm_but_allow_a_listed_coarser_grid():
    symbol = 'NIFTY'
    expiry = '2026-12-29'
    rows = []
    ids = {}
    for k in [25250, 25300, 25350]:
        row = dict(underlying_key=recovery.KEYS[symbol], expiry=expiry, strike_price=k,
                   underlying_spot_price=25280.4)
        for i, side in enumerate(['CE', 'PE']):
            token = f'NSE_FO|{k}{i}'
            ids[token] = [symbol, expiry, k, side]
            row[recovery.SIDES[i]] = dict(instrument_key=token, market_data={}, option_greeks={'iv': 11})
        rows.append(row)
    t = recovery.minute(datetime.fromisoformat(NOW))
    compact = dict(symbol=symbol, minute=t, expiry=expiry, requested_ms=t+20, received_ms=t+40,
                   call_key='NSE_FO|252500', put_key='NSE_FO|252501', atm=25250, spot=25280.4,
                   call_iv=11, put_iv=11, strikes=[[25250,11,11],[25350,11,11]])
    thinned = rows[::2]
    token = ref.current.set(dict(day=DAY, ids=ids))
    try:
        assert recovery.inspect_chain(symbol, expiry, rows, day=DAY)[0][0] == 25300
        assert ref.listed_atm(DAY, symbol, expiry, 25275) == 25250
        with pytest.raises(ValueError):
            recovery.inspect_chain(symbol, expiry, thinned, day=DAY)
        with pytest.raises(ValueError):
            recovery.validate(compact, symbol, False)
        ref.current.set(dict(day=DAY, ids={k:v for k,v in ids.items() if v[2] != 25300}))
        assert recovery.inspect_chain(symbol, expiry, thinned, day=DAY)[0][0] == 25250
        assert recovery.validate(compact, symbol, False)[0][0] == 25250
        # Unexpected closer strike contradicts the dated listing. Withhold both paths.
        with pytest.raises(ValueError):
            recovery.inspect_chain(symbol, expiry, rows, day=DAY)
        mixed = dict(compact, strikes=[[25250,11,11], [25300,11,11], [25350,11,11]])
        with pytest.raises(ValueError):
            recovery.validate(mixed, symbol, False)
        assert recovery.recorded_atm(symbol, expiry, rows) is None
        assert recovery.recorded_atm(symbol, expiry, thinned) is not None
    finally:
        ref.current.reset(token)


@pytest.mark.parametrize("reason", ["incomplete_expiries", "quote_transport"])
def test_partial_secondary_archive_is_private_and_bound_to_correct_minute(tmp_path, reason):
    def leg(k):
        return dict(instrument_key='BSE_FO|'+k, option_greeks={'iv':12.3}, market_data={})
    chain = [dict(underlying_key='BSE_INDEX|SENSEX', expiry=EXP, strike_price=100, underlying_spot_price=100,
                  call_options=leg('200'), put_options=leg('201'))]
    rec = dict(label='SENSEX|'+EXP, data=chain, chain_retrieved_at=NOW,
               retrieved_at=NOW, reason=reason)
    extra = dict(indices={'SENSEX':dict(option_expiries=[EXP,NEXT])}, records=[rec])
    doc = dict(day=DAY, provider='Upstox', mode='snapshot', feed='index-pilot', status='partial',
               records=[], catalogue=dict(indices={},day=DAY), retrieved_at=NOW, archive_only=extra)
    assert primary.include_siblings(doc, 'secondary', DAY) is doc
    reset = ref.current.set(ref.directory(DAY, listed))
    try:
        original = deepcopy(doc)
        native = {s:primary.books.Original() for s in recovery.GROUPS['secondary']}
        for n in native.values():
            n.paths, n.spec = {}, {}
        primary.original(doc, tmp_path/'backup.gz', 'secondary', native, DAY)
        key = (recovery.minute(datetime.fromisoformat(NOW)), EXP)
        assert set(native['SENSEX']) == {key} and native['SENSEX'][key][1]
        assert not native['SENSEX'].books and original == doc
        for change in (dict(reason='stale_or_missing_index'), dict(chain_retrieved_at=DAY+'T10:04:59+05:30')):
            bad = dict(doc, archive_only=dict(extra, records=[dict(rec, **change)]))
            assert not primary.include_siblings(bad, 'secondary', DAY)['records']
        if reason == "quote_transport":
            # A transport-only chain can restore an IV pair, never a full quote.
            info = native['SENSEX'][key]
            assert primary.observation(rec, info[0]) == [primary.books.millis(NOW), 100, 12.3]
            assert primary.choose(None, info) == "Google" and primary.choose(info, info) == "D1"
            for patch in (dict(status="complete"), dict(records=[rec]),
                          dict(records=[{"label":"quotes","data":{"made_up":{}}}]),
                          dict(option_only={"records":[rec]})):
                assert primary.include_siblings(dict(doc, **patch), "secondary", DAY)["records"] == patch.get("records", [])
            for value in ("broker_authorization", "expiry_cutoff", "session_boundary"):
                bad = dict(doc, archive_only=dict(extra, records=[dict(rec, reason=value)]))
                assert not primary.include_siblings(bad, "secondary", DAY)["records"]
            for key_name in ("quote_source", "quote_timestamp"):
                changed = deepcopy(rec)
                changed["data"][0]["put_options"]["market_data"][key_name] = "untrusted"
                bad = dict(doc, archive_only=dict(extra, records=[changed]))
                assert not primary.include_siblings(bad, "secondary", DAY)["records"]
            off_atm = dict(chain[0], strike_price=200, call_options=leg("210"), put_options=leg("211"))
            bad = dict(doc, archive_only=dict(extra, records=[dict(rec, data=chain+[off_atm])]))
            assert not primary.include_siblings(bad, "secondary", DAY)["records"]
            zero = deepcopy(rec)
            zero["data"][0]["call_options"]["option_greeks"]["iv"] = 0
            assert primary.observation(zero, info[0])[-1] is None
        chain[0]['call_options'] = leg('210')
        assert not primary.include_siblings(doc, 'secondary', DAY)['records']
        with pytest.raises(ValueError):
            recovery.inspect_chain('SENSEX', EXP, chain, day=DAY)
        t=key[0]
        compact=dict(symbol='SENSEX', minute=t, expiry=EXP, requested_ms=t+50, received_ms=t+90,
                     call_key='BSE_FO|210',put_key='BSE_FO|201',atm=100,spot=100,
                     call_iv=12,put_iv=13,strikes=[[100,12,13]])
        with pytest.raises(ValueError):
            recovery.validate(compact,'SENSEX',False)
    finally:
        ref.current.reset(reset)


def test_chart_writer_obeys_single_session_identity():
    from scripts.publish_chart_history import captured_iv
    symbol = "NIFTY"
    data = ref.directory(DAY, listed)
    legs = [dict(instrument_key="NSE_FO|00"+str(i), market_data={}, option_greeks=dict(iv=12+i))
            for i in (0, 1)]
    row = dict(underlying_key=recovery.KEYS[symbol], expiry=EXP, strike_price=100,
               underlying_spot_price=100, call_options=legs[0], put_options=legs[1])
    rec = dict(label=symbol+"|"+EXP, data=[row], retrieved_at=NOW)
    doc = dict(day=DAY, records=[rec], retrieved_at=NOW,
               catalogue=dict(indices={symbol: dict(option_expiries=[EXP])}))
    reset = ref.current.set(data)
    try:
        assert captured_iv(doc, symbol, "fixture")["iv"] == 12.5
        row["call_options"], row["put_options"] = row["put_options"], row["call_options"]
        assert captured_iv(doc, symbol, "fixture") is None
    finally:
        ref.current.reset(reset)


def test_dated_directory_outage_blocks_new_write_without_relabeling_history(tmp_path, monkeypatch):
    path = tmp_path / "contract-reference.json"
    day = "2026-12-28"
    reference = ref.directory(day, listed)
    later = ref.directory("2026-12-29", listed)
    now = datetime.fromisoformat(day+"T16:17:00+05:30")
    windows = {"NFO": [(now.replace(hour=9), now.replace(hour=15, minute=45))]}
    calls = []

    def fail(d):
        calls.append(d)
        raise OSError("offline test")

    monkeypatch.setattr(ref, "directory", fail)
    assert recovery.session_directory(day, now, None, {}, path) is None
    assert recovery.session_directory(day, now.replace(hour=10), None, windows, path) is None
    assert recovery.session_directory(DAY, now, None, windows, path) is None
    assert calls == []
    with pytest.raises(ValueError, match="Holding"):
        recovery.session_directory(day, now, None, windows, path)
    assert calls == [day]
    path.write_text(json.dumps(later))
    assert ref.cached_directory(path, day) is None
    path.write_text(json.dumps(dict(later, previous={day:reference["ids"], DAY:ref.seed_ids()})))
    assert ref.cached_directory(path, DAY) is None  # post-close seed cannot prove 0DTE
    assert recovery.session_directory(day, now, None, windows, path) == reference
    assert recovery.session_directory(day, now, "12:15", windows, path) == reference
    assert calls == [day,day]
    path.write_text(json.dumps(dict(reference, ids={"NSE_FO|1": ["NIFTY",EXP,100,"CE"]})))
    with pytest.raises(ValueError, match="Incomplete"):
        ref.cached_directory(path, day)
    workflow = (Path(__file__).parents[2]/".github/workflows/snapshot-recovery.yml").read_text()
    assert workflow.index("restore-keys: eod-chains-v1-") < workflow.index("VL_CONTRACT_REFERENCE:")


def test_bounded_recovery_cache_skips_holidays_and_never_expands_served_directories(tmp_path):
    path = tmp_path / "contract-reference.json"
    for day in ["2026-12-28", "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01",
                "2027-01-02", "2027-01-03", "2027-01-04", "2027-01-05"]:
        result = ref.carry(ref.directory(day, listed), [day], path)
        assert not result["previous"]
        assert len(json.loads(path.read_bytes())["previous"]) <= 5
    assert set(json.loads(path.read_bytes())["previous"]) == {
        "2026-12-29", "2026-12-30", "2026-12-31", "2027-01-01", "2027-01-04"}
    assert ref.cached_directory(path, "2026-12-28") is None
    assert ref.cached_directory(path, "2026-12-29") == ref.directory("2026-12-29", listed)
    assert ref.cached_directory(path, "2027-01-03") is None
    assert ref.cached_directory(path, "2027-01-05") == ref.directory("2027-01-05", listed)


def test_first_review_skips_non_session_and_preserves_fresh_listing_without_cache(tmp_path, monkeypatch):
    day = "2026-12-28"
    make = ref.directory
    monkeypatch.setattr(ref, "directory", lambda d: make(d, listed))
    now = datetime.fromisoformat(day+"T16:17:00+05:30")
    windows = {"NFO": [(now.replace(hour=9), now.replace(hour=15, minute=45))]}
    listing = recovery.session_directory(day, now, None, windows, None)
    assert listing["day"] == day
    sunday = datetime.fromisoformat("2026-12-27T16:17:00+05:30")
    assert recovery.session_directory("2026-12-27", sunday, None, {}, None) is None
    assert recovery.run("2026-12-27", sunday, tmp_path, windows={}) is None
    assert recovery.session_directory(day, now, None, {}, None) is None
    # The listing gate must never certify an empty timing feed as a holiday.
    with pytest.raises(ValueError):
        recovery.run(day, now, tmp_path, windows={})
