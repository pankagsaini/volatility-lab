"""Cross-collector identity and partial-archive checks without external IO."""
from copy import deepcopy
from datetime import datetime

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


def test_partial_secondary_archive_is_private_and_bound_to_correct_minute(tmp_path):
    def leg(k):
        return dict(instrument_key='BSE_FO|'+k, option_greeks={'iv':12.3}, market_data={})
    chain = [dict(underlying_key='BSE_INDEX|SENSEX', expiry=EXP, strike_price=100, underlying_spot_price=100,
                  call_options=leg('200'), put_options=leg('201'))]
    rec = dict(label='SENSEX|'+EXP, data=chain, chain_retrieved_at=NOW,
               retrieved_at=NOW, reason='incomplete_expiries')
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
