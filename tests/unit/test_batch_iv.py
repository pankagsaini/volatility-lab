"""Numerical parity with the scalar Black-76 reference including invalid and ill-conditioned quotes."""
import numpy as np
import pytest

from volatility_lab.pricing import option_math as pricing


def check_reference(*args, **kwargs):
    arrays = np.broadcast_arrays(*args)
    expected = np.array([pricing._solve_black76_iv_scalar(*row, **kwargs)
                         for row in zip(*(a.flat for a in arrays))]).reshape(arrays[0].shape)
    actual = pricing.solve_black76_iv_vec(*args, **kwargs)
    assert expected.shape == actual.shape
    np.testing.assert_allclose(actual, expected, atol=1e-8, rtol=1e-8, equal_nan=True)


def test_iv_block_boundaries_broadcast_expiry_and_wings():
    random = np.random.default_rng(193)
    k = random.integers(80, 121, (11, 785)) * 250.
    f = 25000.
    t = np.array([0, -1, 1/1440, .1, 1, 2, 6, 12, 30, 90, 365])[:, None] / 365
    kind = np.where(random.random(k.shape) > .5, "CE", "PE")
    vols = random.uniform(.035, .75, k.shape)
    prices = pricing.black76_greeks_vec(f, k, t, .058, vols, kind)["price"]
    check_reference(prices, f, k, t, .058, kind)


@pytest.mark.parametrize("kwargs", [{}, {"bounds": (.05, .25)}, {"tol": 1e-12}])
def test_iv_mixed_boundaries_and_aliases(kwargs):
    prices = np.array([0, np.nan, np.inf, -1, 1e-11, 2, 5, 100., 105., 99.999999999])[:, None]
    k = [100., 100., 100., 100., 95., 100., 100., -10, np.nan, 100.]
    kind = ["CE", " pe ", "call", " Put", "C", "P", "bad", "CE", "CE", "CE"]
    check_reference(prices, 100., k, .25, 0., kind, **kwargs)


@pytest.mark.parametrize("kind,f,k", [("CE", 25000., 40000.), ("PE", 40000., 25000.)])
def test_low_premium_is_not_the_volatility_floor(kind, f, k):
    premium = pricing.black76_greeks(f, k, .125, .05, .2, kind)["price"]
    assert 0 < premium < 1e-8
    assert pricing.solve_black76_iv(premium, f, k, .125, .05, kind) == pytest.approx(.2, abs=1e-8)
    result = pricing.solve_black76_iv_vec(np.full(64, premium), f, k, .125, .05, kind)
    np.testing.assert_allclose(result, .2, atol=1e-8)
    assert np.isnan(pricing.solve_black76_iv(premium, f, k, .125, .05, kind, bounds=(.01, .1)))


def test_iv_endpoint_and_many_invalid_prices():
    k = np.full(64, 100.)
    vols = np.tile([.0001, 5., 6., .00001], 16)
    price = pricing.black76_greeks_vec(100., k, .01, 0., vols, "CE")["price"]
    check_reference(price, 100., k, .01, 0., "CE")
    check_reference(price, 100., k, 0., 0., "CE")
