"""Policy tests use explicit fixture inputs, never network or production assumptions."""
from copy import deepcopy
from datetime import datetime, timezone
import math
import unittest
from volatility_lab.pricing_policy import select_model, recorded_inputs


class TestPricingSelection(unittest.TestCase):
    def setUp(self):
        self.stamp = '2026-11-13T04:30:00Z'
        self.expiry = '2026-11-17'
        self.args = dict(spot=25000, expiry=self.expiry, as_of=self.stamp, spot_timestamp=self.stamp,
                         years=4/365, rate=.06, dividend=.0142)
        book = dict(bid_price=198, ask_price=202, bid_qty=100, ask_qty=100, timestamp=self.stamp)
        self.chain = [dict(expiry=self.expiry, strike_price=25000,
                           call_options={'market_data':deepcopy(book)}, put_options={'market_data':deepcopy(book)})]
        self.future = dict(lot_size=65, expiry=self.expiry, bid=25019, ask=25021, bid_qty=100, ask_qty=100, timestamp=self.stamp)

    def test_weekly_requires_synchronized_spot_and_unique_atm(self):
        args = dict(self.args, weekly=True)
        for leg in ("call_options", "put_options"):
            self.chain[0][leg]["market_data"]["timestamp"] = "2026-11-13T04:29:54Z"
        self.assertIsNone(select_model(self.chain, **args)["model"])
        args["spot_timestamp"] = "2026-11-13T04:29:59Z"
        self.assertEqual(select_model(self.chain, **args)["source"], "synthetic_forward")
        duplicate = deepcopy(self.chain[0])
        duplicate["put_options"]["market_data"].update(bid_price=100, ask_price=102)
        self.assertIsNone(select_model(self.chain + [duplicate], **args)["model"])

    def test_exact_expiry_precedence(self):
        selection = select_model(self.chain, **self.args, future_quote=self.future)
        self.assertEqual((selection['model'],selection['source'],selection['forward']), ('black76','listed_future',25020))
        self.future['expiry'] = '2026-11-24'
        self.assertEqual(select_model(self.chain, **self.args, future_quote=self.future)['source'],'synthetic_forward')

    def test_matched_future_must_be_synchronous_tight_and_executable(self):
        for change in (dict(lot_size=None), dict(bid_qty=64), dict(ask_qty=1),
                       dict(ask=25100), dict(timestamp='2026-11-13T04:29:54Z')):
            decision = select_model(self.chain, **self.args, future_quote={**self.future, **change})
            self.assertIsNone(decision['model'])
        self.chain[0]['put_options']['market_data']['timestamp'] = '2026-11-13T04:29:54Z'
        self.assertIsNone(select_model(self.chain, **self.args, future_quote=self.future)['model'])

    def test_strict_three_percent_boundary_and_one_wide_leg(self):
        for spread in [2.999,3,3.001,20]:
            self.chain[0]['put_options']['market_data'].update(bid_price=200-spread,ask_price=200+spread)
            result = select_model(self.chain, **self.args)
            self.assertEqual(result['model'], 'black76')
            self.assertEqual(result['source'], 'synthetic_forward' if spread < 3 else 'cost_of_carry_forward')

    def test_stale_crossed_missing_and_desynchronized(self):
        for updates in [dict(timestamp='2026-11-13T04:27:59Z'),dict(bid_price=203),dict(bid_qty=0),
                        dict(timestamp='2026-11-13T04:29:54Z')]:
            chain=deepcopy(self.chain);chain[0]['put_options']['market_data'].update(updates)
            self.assertEqual(select_model(chain, **self.args)['source'],'cost_of_carry_forward')
        self.args['rate']=None
        self.assertIsNone(select_model(self.chain, **self.args, future_quote=self.future)['model'])
        self.args['rate']=.06;self.args['dividend']=None
        self.assertIsNone(select_model([], **self.args)['model'])
        self.args['dividend']=.0142;self.args['spot_timestamp']='2026-11-12T04:30:00Z'
        self.assertIsNone(select_model(self.chain, **self.args)['model'])

    def test_weekly_only_uses_tight_same_expiry_parity(self):
        self.chain[0]['call_options']['market_data'].update(bid_price=216, ask_price=220)
        args = dict(self.args, weekly=True, future_quote=self.future)
        selected = select_model(self.chain, **args)
        self.assertEqual(selected['source'], 'synthetic_forward')
        self.assertAlmostEqual(selected['forward'], 25000 + 18*math.exp(.06*4/365))
        self.future['expiry'] = '2026-11-24'
        self.chain[0]['put_options']['market_data']['bid_qty'] = 0
        self.assertIsNone(select_model(self.chain, **args)['model'])

    def test_archive_sources_cannot_look_ahead(self):
        source=dict(rate_source=dict(source='https://www.rbi.org.in/',sha256='a'*64,checked_at=self.stamp,
                                     yield_percent=math.expm1(.06*91/365)*365/91*100,model_rate=.06),
                    dividend_source=dict(source='https://www.niftyindices.com/Factsheet/ind_nifty50.pdf',sha256='b'*64,yield_percent=1.42,
                                         checked_at=self.stamp,as_of='2026-10-30',model_yield=.0142))
        self.assertEqual(recorded_inputs(source,'NIFTY',self.stamp),(.06,.0142))
        self.assertEqual(recorded_inputs(source,'NIFTY','2026-11-12T04:30:00Z'),(None,None))
        self.assertEqual(recorded_inputs({},'NIFTY',self.stamp),(None,None))
        for field, bad in [('sha256','fake'),('model_rate',.25),('yield_percent',None)]:
            payload = deepcopy(source)
            payload['rate_source'][field] = bad
            self.assertEqual(recorded_inputs(payload,'NIFTY',self.stamp),(None,.0142))
        for field, bad in [('sha256','fake'),('model_yield',.025),('checked_at','2026-10-29T12:00:00Z')]:
            payload = deepcopy(source)
            payload['dividend_source'][field] = bad
            self.assertEqual(recorded_inputs(payload,'NIFTY',self.stamp),(.06,None))

    def test_subday_and_expired(self):
        self.args['years']=.01/365
        self.assertEqual(select_model(self.chain, **self.args)['model'],'black76')
        self.args['years']=0
        self.assertIsNone(select_model(self.chain, **self.args)['model'])


class TestPricingNumerics(unittest.TestCase):
    def test_black76_price_and_forward_greeks_for_carry(self):
        from volatility_lab.pricing_policy import price_observed_option
        from volatility_lab.option_math import bsm_greeks, black76_greeks, DEFAULT_PRICING_MODEL
        self.assertEqual(DEFAULT_PRICING_MODEL,'black76')
        T,r,q,vol=30/365,.058,.0142,.22
        F=25000*math.exp((r-q)*T)
        for kind in ['CE','PE']:
            price=bsm_greeks(25000,25200,T,r,vol,kind,dividend=q)['price']
            self.assertAlmostEqual(price,black76_greeks(F,25200,T,r,vol,kind)['price'],places=8)
            selected=dict(model='black76',forward=F,rate=r,dividend=q)
            result=price_observed_option(price,25200,T,kind,selected,spot=25000)
            self.assertAlmostEqual(result['iv'],vol,places=7)
            reference=black76_greeks(F,25200,T,r,vol,kind)
            for field in ('delta', 'gamma', 'vega', 'theta'):
                self.assertAlmostEqual(result[field], reference[field], places=6)
            self.assertIsNone(price_observed_option(
                price,25200,T,kind,{**selected,'forward':None},spot=25000)['iv'])


if __name__ == '__main__':
    unittest.main()


def test_atm_requires_unique_nearest_pair_and_valid_books():
    from volatility_lab.pricing.synthetic_future import calculate
    t, expiry = '2026-12-23T12:00:00+05:30', '2026-12-29'
    base = dict(spot=25000, rate=.06, years=6/365, expiry=expiry, as_of=t, spot_timestamp=t,
                dividend=.01, lot_size=65)
    rows = [dict(expiry=expiry, strike=25000, option_type=k, bid=199, ask=201,
                 timestamp=t, bid_qty=65, ask_qty=65) for k in ('CE', 'PE')]
    future = dict(expiry=expiry, lot_size=65, timestamp=t, bid=25019, ask=25021, bid_qty=65, ask_qty=65)
    assert calculate(rows, **base)['Model ATM IV'] > 0
    for changes in [dict(ask=210), dict(bid_qty=64), dict(lot_size=80),
                    dict(timestamp='2026-12-23T11:59:54+05:30')]:
        changed = [dict(rows[0], **changes), rows[1]]
        for f in (None, future):
            result = calculate(changed, **base, future_quote=f)
            assert result['Model ATM IV'] is None and result['Synthetic future'] is None
        assert calculate(changed, **base, weekly=True)['Model ATM IV'] is None
    adjacent = [dict(row, strike=25050) for row in rows]
    for invalid in [rows + [rows[0]], [rows[0]] + adjacent]:
        assert calculate(invalid, **base)['Model ATM IV'] is None
    wide = calculate([dict(rows[0],ask=210),rows[1]], **base, future_quote=future)
    assert wide['Month future LTP'] == 25020
