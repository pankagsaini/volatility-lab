from datetime import date, datetime, time, timedelta
import math
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

import pandas as pd

from volatility_lab.backtest.backtest_signals import decide, load_signals
from volatility_lab.core.market_calendar import IST, is_trading_day
from volatility_lab.research.surface_norms import close_forecast_norms
from volatility_lab.services.option_context import enrich_daily_context, history_norms, prior_surface_context
from volatility_lab.services.option_context import recorded_forecast_context
from volatility_lab.storage.close_forecasts import record_close_forecasts
from volatility_lab.storage.snapshot_history import save


def surface(day, iv, **changes):
    minute = datetime.combine(day, time(15, 15), IST)
    return {
        'symbol': 'NIFTY', 'cycle': 'WEEK', 'date': str(day), 'minute': int(minute.timestamp()),
        'available_at': (minute + timedelta(minutes=1)).isoformat(), 'source': 'upstox_live',
        'calibration_id': None, 'expiry': str(day + timedelta(days=6)), 'atm_iv_pct': iv,
        **changes,
    }


class SurfaceHistoryTest(unittest.TestCase):
    def test_prior_samples_provenance_ties_horizons_and_dte(self):
        day = date(2026, 11, 27)
        days = [d.date() for d in pd.date_range('2026-09-01', periods=50) if is_trading_day(d.date())][:20]
        rows = [surface(d, 10 if i < 10 else 20, term_slope_pp=-1 if i < 5 else 1)
                for i, d in enumerate(days)]
        rev = {'source': 'dhan_historical', 'calibration_id': 'review-1'}
        rows[0].update(**rev, expiry=None)
        rows += [
            surface(date(2024, 1, 2), 11, **rev), surface(date(2022, 1, 3), 18, **rev),
            surface(days[1], 99, **rev),
            surface(date(2026, 11, 17), 800, **dict(rev, available_at='2027-01-01T18:00:00+05:30')),
            surface(date(2026, 11, 18), 800, source='dhan_historical'), surface(day, 600),
            surface(date(2026, 11, 19), 800, symbol='BANKNIFTY', cycle='MONTH'),
        ]
        current = surface(day, 10, term_slope_pp=0)
        norms = history_norms(rows, current)
        self.assertEqual([norms[h]['atm_iv_pct']['n'] for h in ('1y', '3y', '5y')], [20, 21, 22])
        stat = norms['1y']['atm_iv_pct']
        self.assertEqual(stat['source'], 'blended')
        self.assertEqual((stat['rank'], stat['percentile'], stat['sources']),
                         (0, 25, {'upstox_live': 19, 'dhan_historical': 1}))
        self.assertAlmostEqual(stat['z_score'], -math.sqrt(19 / 20))
        self.assertEqual(norms['1y']['term_slope_pp']['backwardation_pct'], 25)
        self.assertIsNone(norms['1y']['dte_atm_iv_pct']['percentile'])
        self.assertEqual(norms['1y']['dte_atm_iv_pct']['n'], 19)
        self.assertIsNone(norms['1y']['skew_5_pp']['value'])
        self.assertFalse(history_norms(rows, current, as_of='2026-11-27T12:00:00+05:30'))
        extra = surface(date(2026, 11, 16), 20, source='dhan_historical', calibration_id='other')
        self.assertEqual(history_norms(rows + [extra], current)['1y']['atm_iv_pct']['sources'], {'upstox_live': 19})
        rows[0]['expiry'] = str(days[0] + timedelta(days=6))
        self.assertEqual(history_norms(rows, current)['1y']['dte_atm_iv_pct']['n'], 19)
        rows[0]['expiry_source'] = 'calendar_and_traded_candles'
        self.assertEqual(history_norms(rows, current)['1y']['dte_atm_iv_pct']['n'], 20)

    def test_flat_series_and_missing_sessions(self):
        now = date(2026, 11, 27)
        rows = [surface(x.date(), 14) for x in pd.bdate_range('2026-10-01', periods=21)]
        current = surface(now, 14)
        stat = history_norms(rows, current)['1y']['atm_iv_pct']
        self.assertIsNone(stat['z_score'])
        self.assertIsNone(stat['rank'])
        self.assertEqual(stat['percentile'], 50)
        self.assertEqual(prior_surface_context(rows, '2026-11-30T09:15:00+05:30'), {})

    def test_real_decision_time_prior_filter_without_fabricated_contract_quote(self):
        rows = [surface(x.date(), 14) for x in pd.bdate_range('2026-10-01', periods=21)]
        rows.append(surface(date(2026, 11, 27), 16, available_at='2026-11-30T10:30:00+05:30'))
        key = 'prior_atm_iv_pct_percentile_1y'
        with tempfile.TemporaryDirectory() as temp:
            signals = load_signals('NIFTY', Path(temp) / 'absent.sqlite', history_rows=rows)
        evidence = {}
        def decision(at, filters):
            return decide(signals, '2026-12-02', '2026-11-30', at, filters, evidence=evidence)[0]
        self.assertFalse(decision('10:29', [(key, 100, 100)]))
        self.assertTrue(decision('10:30', [(key, 100, 100)]))
        self.assertEqual(evidence[key]['sources'], {'upstox_live': 21})
        self.assertFalse(decision('10:30', [('iv', 0, 150), (key, 100, 100)]))
        self.assertEqual(list(signals), [])

    def test_statistic_receipt_includes_later_calibration_release(self):
        history = [surface(d.date(), 16) for d in pd.bdate_range('2026-09-01', periods=20)]
        release = '2026-11-30T10:30:00+05:30'
        history[0].update(source='dhan_historical', calibration_id='review-2', available_at=release)
        history.append(surface(date(2026, 11, 27), 17))
        with tempfile.TemporaryDirectory() as folder:
            rows = load_signals('NIFTY', Path(folder) / 'absent.sqlite', history_rows=history)
        key = 'prior_atm_iv_pct_percentile_1y'
        evidence = {}
        def apply(at):
            return decide(rows, '2026-12-01', '2026-11-30', at, [(key, 100, 100)], evidence=evidence)[0]
        self.assertFalse(apply('10:29'))
        self.assertTrue(apply('10:30'))
        self.assertEqual(evidence[key]['available_at'], release)
        self.assertEqual((evidence[key]['source'], evidence[key]['surface_source']), ('blended', 'upstox_live'))
        self.assertEqual(evidence[key]['surface_available_at'], history[-1]['available_at'])

    def test_vrp_requires_consecutive_prior_closes_and_ignores_current_close(self):
        days = [d.date() for d in pd.date_range('2026-06-01', periods=80) if is_trading_day(d.date())]
        day = days[40]
        close = [100 + i % 3 for i in range(len(days))]
        frame = pd.DataFrame(dict(Date=days, Close=close, Open=close, High=close, Low=close))
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / 'nifty_one_year.csv'
            frame.to_csv(path, index=False)
            sample = surface(day, 25)
            one = enrich_daily_context('NIFTY', temp, [sample])[0]
            self.assertEqual(one['hv30_through'], str(days[39]))
            self.assertAlmostEqual(one['vrp_pp'], 25 - one['hv30_pct'])
            frame.loc[40, ['Close', 'Open', 'High', 'Low']] = 300
            frame.to_csv(path, index=False)
            self.assertEqual(enrich_daily_context('NIFTY', temp, [sample])[0]['vrp_pp'], one['vrp_pp'])
            frame.drop(index=20).to_csv(path, index=False)
            self.assertIsNone(enrich_daily_context('NIFTY', temp, [sample])[0]['vrp_pp'])

    def test_archived_index_closes_include_muhurat_and_require_every_session(self):
        from volatility_lab.core.market_calendar import CalendarHorizonError
        from volatility_lab.services.option_context import _index_close_session

        root = Path(__file__).resolve().parents[2] / 'volatility_lab/data'
        targets = {
            '2021-11-08': '2021-11-04', '2022-10-25': '2022-10-24',
            '2022-10-27': '2022-10-25', '2023-01-02': '2022-12-30',
        }
        for symbol in ('NIFTY', 'BANKNIFTY'):
            frame = pd.read_csv(root / f'{symbol.lower()}_one_year.csv')
            for year in (2021, 2022):
                days = pd.date_range(f'{year}-01-01', f'{year}-12-31').date
                expected = {d.isoformat() for d in days if _index_close_session(d)}
                observed = set(frame.loc[frame.Date.str.startswith(str(year)), 'Date'])
                self.assertEqual(expected, observed)
            rows = [surface(date.fromisoformat(day), 15, symbol=symbol) for day in targets]
            actual = enrich_daily_context(symbol, root, rows)
            self.assertEqual({r['date']: r['hv30_through'] for r in actual}, targets)
            self.assertTrue(all(r['vrp_pp'] == 15 - r['hv30_pct'] for r in actual))
        self.assertFalse(_index_close_session(date(2022, 10, 26)))
        with self.assertRaises(CalendarHorizonError):
            is_trading_day(date(2022, 10, 24))
        with tempfile.TemporaryDirectory() as temp:
            shortened = frame.loc[frame.Date.between('2022-08-01', '2022-10-25') & (frame.Date != '2022-10-24')]
            shortened.to_csv(Path(temp) / 'banknifty_one_year.csv', index=False)
            self.assertIsNone(enrich_daily_context('BANKNIFTY', temp, [rows[1]])[0]['hv30_pct'])

    def test_absent_optional_store_never_opens_network(self):
        from volatility_lab.services.option_context import load_daily_context

        with mock.patch.dict('os.environ', {}, clear=True):
            self.assertEqual(load_daily_context('NIFTY', '.'), [])

    def test_close_forecast_dates_eligibility_and_availability(self):
        def close_row(day):
            at = day.isoformat() + 'T15:40:00+05:30'
            expiry = str(day + timedelta(days=7))
            row = {'Instrument': 'NIFTY', 'As of': at, 'Retrieved at': at, 'Expiry': expiry,
                   'Source': 'Upstox supplied IV', 'Config': 'same', 'IV': 18}
            for model in ('GARCH', 'EGARCH'):
                row.update({f'{model} expiry RV': 15, f'{model} training through': str(day),
                            f'{model} as of': at, f'{model} expiry': expiry, f'{model} available at': at})
            return row
        current = close_row(date(2026, 11, 27))
        dates = [d.date() for d in pd.date_range('2026-09-01', periods=50) if is_trading_day(d.date())][:20]
        rows = [close_row(d) for d in dates]
        rows[0]['EGARCH expiry'] = '2030-01-01'
        rows[1]['GARCH training through'] = '2020-01-01'
        rows[2]['GARCH available at'] = '2027-01-01T00:00:00Z'
        stats = close_forecast_norms(rows, current, current['As of'])['1y']
        self.assertEqual((stats['iv_minus_garch_pp']['value'], stats['iv_minus_garch_pp']['n']), (3, 18))
        self.assertEqual(stats['iv_minus_egarch_pp']['n'], 19)
        self.assertFalse(close_forecast_norms(rows, dict(current, **{'As of': '2026-11-27T15:15:00+05:30'}),
                                             current['As of']))

    def test_eod_release_reaches_saved_radar_without_replaying_or_overwriting(self):
        day = date(2026, 11, 23)
        expiry = '2026-12-01'
        origin = datetime.combine(day, time(15, 40), IST)
        received = origin + timedelta(seconds=12)
        published = origin + timedelta(minutes=65)
        frame = pd.DataFrame({'Date': [str(day)], 'Close': [24500.0]})
        def model(name):
            return mock.Mock(return_value={'Expiry': expiry, 'As of': origin.isoformat(), 'Training through': str(day),
                                          name + ' expiry RV': 14 if name == 'GARCH' else 15, 'Version': 'test'})
        fits = [(name, model(name)) for name in ('GARCH', 'EGARCH')]
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'monitor.sqlite'
            row = {'Instrument': 'NIFTY', 'Expiry': expiry, 'Source': 'Upstox supplied Greeks', 'IV': 18,
                   'Capture source': 'Google Drive', 'As of': (received - timedelta(seconds=1)).isoformat(),
                   'Retrieved at': received.isoformat()}
            save(path, 'same', row)
            save(path, 'same', {**row, 'Expiry': '2026-11-30', 'Retrieved at': (origin - timedelta(minutes=10)).isoformat()})
            def run(now):
                record_close_forecasts(path, 'NIFTY', frame, day, (origin + timedelta(minutes=20)).isoformat(),
                                       clock=lambda: now, models=fits)
            run(published + timedelta(days=1))
            run(published)
            run(published + timedelta(minutes=2))
            self.assertTrue(all(fit.call_count == 1 for _, fit in fits))
            # An ordinary re-import replaces the raw row. The model releases remain immutable.
            save(path, 'same', row)
            with closing(sqlite3.connect(path)) as db:
                payloads = [json.loads(rec[0]) for rec in db.execute('SELECT payload FROM close_forecasts')]
            self.assertEqual(len(payloads), 2)
            target = {**row, 'As of': (published + timedelta(days=1)).isoformat(), 'Config': 'same'}
            self.assertFalse(recorded_forecast_context(folder, target, published - timedelta(seconds=1)))
            context = recorded_forecast_context(folder, target, published)
            self.assertEqual(context['quote_as_of'], row['As of'])
            self.assertEqual(context['quote_received_at'], row['Retrieved at'])
            self.assertEqual(context['norms']['1y']['iv_minus_garch_pp']['value'], 4)
            self.assertEqual(context['norms']['1y']['iv_minus_egarch_pp']['value'], 3)
