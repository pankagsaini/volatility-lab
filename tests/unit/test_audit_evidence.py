"""Independent arithmetic, selection, timing and release tests. Offline data only."""
from dataclasses import asdict
import json
from math import log, sqrt
from pathlib import Path
import re
from statistics import mean, variance
import tomllib

import pandas as pd
import pytest

from volatility_lab.backtest.broker_charges import charge, exercise_stt
from volatility_lab.core.vol_lib import rolling_rv_suite
from volatility_lab.forecasting import expiry_forecast as forecast

ROOT = Path(__file__).resolve().parents[2]
DAY = '2026-11-17'


def test_transaction_side_and_dated_inputs():
    sell = charge(DAY, 'options', 100, 65, 'sell')
    assert sell == charge(DAY, 'option', 100, 65, '  SelL ') == charge(DAY, 'opt', -1, 100, 65)
    assert sell['STT'] > 0 and sell['Stamp duty'] == 0
    assert charge(DAY, 'options', 100, 65, 'buy')['STT'] == 0
    for args in [(DAY, 'option', 100, 65, 'other'), (DAY, 'equity', 100, 65, 'sell'),
                 (DAY, 'option', 100, 65, None), (DAY, 'option', 0, 100, 65),
                 (DAY, 'option', 100, 65.5, 'buy'), (DAY, 'future', 100, 65, 'exercise'),
                 (DAY, 'option', float('nan'), 65, 'sell'), (DAY+'bad', 'opt', 100, 65, 'buy')]:
        with pytest.raises(ValueError):
            charge(*args)
    for invalid in [float('nan'), -1, float('inf'), True]:
        with pytest.raises(ValueError):
            exercise_stt(DAY, invalid, 65)


@pytest.mark.parametrize('symbol', ['nifty', 'banknifty'])
def test_independent_daily_range_estimators(symbol):
    frame = pd.read_csv(ROOT / 'volatility_lab/data' / (symbol+'_one_year.csv')).tail(751)
    # Scalar recurrence and sample variances calculated without pandas rolling windows.
    rows = list(frame.itertuples())
    overnight, body, rs, parkinson, gk = [], [], [], [], []
    ewma = None
    for prev, row in zip(rows, rows[1:]):
        o, h, low, c = row.Open, row.High, row.Low, row.Close
        overnight.append(log(o / prev.Close))
        body.append(log(c / o))
        rs.append(log(h / o) * log(h / c) + log(low / o) * log(low / c))
        parkinson.append(log(h / low)**2 / (4 * log(2)))
        gk.append(log(h / low)**2 / 2 - (2 * log(2)-1) * body[-1]**2)
        squared = log(c / prev.Close)**2
        ewma = squared if ewma is None else .94 * ewma + .06 * squared
    for n in [10, 20, 30]:
        w = .34 / (1.34 + (n+1)/(n-1))
        yz = variance(overnight[-n:]) + w*variance(body[-n:]) + (1-w)*mean(rs[-n:])
        actual = rolling_rv_suite(frame, n).iloc[-1]
        for field, value in dict(yang_zhang_rv=yz, parkinson_rv=mean(parkinson[-n:]),
                                 garman_klass_rv=mean(gk[-n:]), rogers_satchell_rv=mean(rs[-n:]),
                                 ewma_next_session_vol=ewma).items():
            assert actual[field] == pytest.approx(sqrt(245 * value), abs=1e-12)


def test_aligned_models_refuse_holes_and_record_path(monkeypatch):
    from volatility_lab.forecasting import egarch
    import numpy as np
    frame = pd.read_csv(ROOT / 'volatility_lab/data/nifty_one_year.csv').query('Date <= "2026-11-11"')
    args = '2026-11-17', '2026-11-11T16:15:00+05:30'
    seen = []

    def garch(training, *_args, **_kwargs):
        seen.append(training.Close)
        return None, {'warnings': []}, pd.DataFrame({'Daily conditional vol %': [18.] * 10}), None

    def asymmetric(training):
        seen.append(training.Close)
        return np.ones(10) * .0001, 'Ready', len(training)-1

    monkeypatch.setattr(forecast, 'fit_garch', garch)
    monkeypatch.setattr(egarch, 'fit_egarch', asymmetric)
    base = forecast.expiry_forecast(frame, *args)
    term = forecast.term_structure_forecast(frame, *args)
    assert term['Comparison ready'] is True
    assert seen[0].equals(seen[1]) and len(seen[0]) == 751
    for field in ['Training from', 'Training through', 'Training SHA256', 'Training returns', 'Trading sessions']:
        assert base[field] == term[field]
    for method in [forecast.expiry_forecast, forecast.term_structure_forecast]:
        with pytest.raises(ValueError, match='session'):
            method(frame.drop(frame.index[-500]), *args)
    monkeypatch.setattr(egarch, 'fit_egarch', lambda _: (None, 'No fit', 0))
    assert not forecast.term_structure_forecast(frame, *args)['Comparison ready']


def test_candle_review_cannot_promote_a_diagnostic(tmp_path):
    from scripts.research.alpha_research_cycles import BASES, metrics
    from scripts.research.alpha_research_review import main
    c = BASES[0]
    trades = []
    for i, day in enumerate(pd.bdate_range('2025-01-02', periods=31)):
        net = -5 if i % 4 == 0 else 10
        trades.append(dict(strategy=c.name, factor=1, split='validation', symbol='NIFTY', day=str(day.date()),
                           exit_day=str(day.date()), expiry='2025-03-31', legs='CE+PE', entry_marks='100+100',
                           status='closed' if i < 30 else 'unresolved_exit', net2=net if i < 30 else None,
                           gross=net+2, fees2=1, slip2=1, regime=['Low', 'Typical'][i % 2]))
    ledger = pd.DataFrame(trades)
    (tmp_path/'holdout').mkdir()
    for split, root in [('validation', tmp_path), ('holdout', tmp_path/'holdout')]:
        ledger.assign(split=split).to_csv(root/'trades.csv.gz', index=False)
        summary = metrics(ledger, 2)
        summary.update(execution_evidence='timestamped_L1', unresolved=0)
        pd.DataFrame([dict(strategy=c.name, factor=1, split=split, ticks=2, **summary)]).to_csv(
            root/'metrics.csv', index=False)
    pd.DataFrame([dict(strategy=c.name, cycle4_pass=True, stable=True, finalist=False)]).to_csv(
        tmp_path/'gates.csv', index=False)
    (tmp_path/'finalists.json').write_text('[]')
    (tmp_path/'diagnostic-manifest.json').write_text(json.dumps([asdict(c)]))
    main(tmp_path)
    gates = pd.read_csv(tmp_path/'gates.csv').iloc[0]
    assert not gates.finalist and not gates.strict_validation_pass
    assert not json.loads((tmp_path/'finalists.json').read_text())


def test_workflow_locks_cover_existing_clients_and_bootstrap():
    tools = ROOT / '.github/tools'
    packages = tomllib.loads((tools / 'uv.lock').read_text(encoding='utf-8'))['package']
    locked = {p['name']: p['version'] for p in packages}
    assert 'orjson' not in locked
    for row in (ROOT / 'scripts/broker_history/requirements.txt').read_text().splitlines():
        if row.strip() and not row.startswith('#'):
            name, version = row.strip().split('==')
            assert locked[name] == version
    for package in packages:
        if 'registry' in package.get('source', {}):
            assert package['wheels']
            assert all(re.fullmatch(r'sha256:[0-9a-f]{64}', w['hash']) for w in package['wheels'])
    assert re.search(r'^uv==[0-9.]+ --hash=sha256:[a-f0-9]{64}$',
                     (tools / 'bootstrap.txt').read_text(), re.M)
    for path in (ROOT / '.github/workflows').glob('*.yml'):
        text = path.read_text()
        assert 'pip install uv==' not in text and 'pip install --upgrade pip' not in text
        assert 'google-api-python-client==' not in text
        if 'uv export ' in text:
            assert '--require-hashes -r .github/tools/bootstrap.txt' in text
    ci = (ROOT / '.github/workflows/ci.yml').read_text()
    assert 'npm audit --package-lock-only --audit-level=high' in ci
    assert 'pip_audit --requirement "$RUNNER_TEMP/broker.txt"' in ci


def test_release_controls():
    workflows = ROOT / '.github/workflows'
    for path in workflows.glob('*.yml'):
        text = path.read_text(encoding='utf-8')
        for ref in re.findall(r'uses:\s+actions/[\w/-]+@(\S+)', text):
            assert re.fullmatch('[a-f0-9]{40}', ref), path
    pages = (workflows/'pages.yml').read_text()
    for job in ('build', 'deploy'):
        assert (f"{job}:\n    if: github.ref == 'refs/heads/master' && github.ref_protected && "
                "github.repository == 'pankagsaini/volatility-lab'") in pages
    assert 'sha256sum index.html *.json' in pages and 'cmp -s homepage.html index.html' in pages
    assert 'test -s index-pilot-history.json' in pages
    ci = (workflows/'ci.yml').read_text()
    assert "needs: broker-history" in ci and "needs.broker-history.result != 'success'" in ci
    for filename in ['secondary-atm-iv.yml', 'dhan-options-backfill.yml']:
        assert "vars.VL_ALLOW_HISTORICAL_DOWNLOADS == 'true'" in (workflows/filename).read_text()
    assert 'public Backtest tab' not in (ROOT/'archive/README.md').read_text(encoding='utf-8')
    for path in workflows.glob('*.yml'):
        src = path.read_text()
        assert src.count("uses: actions/checkout@") == src.count("persist-credentials: false"), path


def test_archive_credentials_are_role_scoped_and_no_fallback(monkeypatch):
    from scripts.archive_access import grant, READ_SCOPE
    from scripts import replay_capture_source as source
    from unittest.mock import MagicMock

    for field in ['REFRESH_TOKEN', 'CLIENT_ID', 'CLIENT_SECRET']:
        monkeypatch.delenv('DHAN_DRIVE_'+field, raising=False)
    monkeypatch.setenv('VL_DRIVE_MODE', 'isolated')
    monkeypatch.delenv('VL_ARCHIVE_READER', raising=False)
    with pytest.raises(ValueError):
        grant('reader')
    fixture = dict(role='reader', refresh_token='fixture', client_id='offline', client_secret='fixture')
    monkeypatch.setenv('VL_ARCHIVE_READER', json.dumps(fixture))
    for mode in ('', 'legacy'):
        monkeypatch.setenv('VL_DRIVE_MODE', mode)
        with pytest.raises(ValueError, match='mixed'):
            grant('reader')
    monkeypatch.setenv('VL_DRIVE_MODE', 'isolated')
    monkeypatch.setenv('VL_ARCHIVE_WRITER', json.dumps(dict(fixture, role='writer')))
    with pytest.raises(ValueError, match='reused'):
        grant('writer')
    with pytest.raises(ValueError, match='reused'):
        grant('reader')
    monkeypatch.setenv('VL_ARCHIVE_WRITER', json.dumps(dict(fixture, role='writer', refresh_token='other')))
    request = MagicMock()
    response = request.return_value.__enter__.return_value
    response.status_code = 200
    monkeypatch.setattr(source.requests, 'post', request)
    for scope in ['', 'other', READ_SCOPE+' other']:
        response.json.return_value = dict(scope=scope, access_token='fixture')
        with pytest.raises(source.DriveUnavailable):
            source.existing_archive_token()
    response.json.return_value = dict(scope=READ_SCOPE, access_token='fixture')
    assert source.existing_archive_token() == 'fixture'
    assert request.call_args.kwargs['data']['scope'] == READ_SCOPE
    monkeypatch.setenv('DHAN_DRIVE_CLIENT_ID', 'other')
    with pytest.raises(ValueError, match='mixed'):
        grant('reader')
