"""Reproducible asymmetric EGARCH forecasts in daily return variance units."""
from functools import lru_cache
import warnings

import numpy as np
from arch import arch_model

from volatility_lab.core.vol_lib import validate_ohlc
from volatility_lab.forecasting.forecast import HORIZON_CAP

TRAINING_RETURNS = 750
MIN_RETURNS = 500
SIMULATIONS = 20000
SEED = 20261115


def _project(fitted, shocks):
    """Mean daily variances for the zero-mean Gaussian EGARCH(1,1,1) fit."""
    params = fitted.params
    omega, alpha, gamma, beta = (float(params[k]) for k in ('omega', 'alpha[1]', 'gamma[1]', 'beta[1]'))
    sigma = float(np.asarray(fitted.conditional_volatility)[-1])
    residual = float(np.asarray(fitted.resid)[-1])
    if not np.isfinite(sigma) or sigma <= 0 or not np.isfinite(residual):
        raise ValueError('EGARCH produced an invalid final state.')

    center = np.sqrt(2 / np.pi)
    z = residual / sigma
    # The first forecast uses the last observed shock. Future steps use the
    # preceding simulated shock, with the same path-major draw order as arch.
    initial = omega + alpha * (abs(z) - center) + gamma * z + beta * np.log(sigma**2)
    paths, horizon = shocks.shape
    log_var = np.full(paths, initial)
    work = np.empty_like(log_var)
    result = np.empty(horizon)
    result[0] = np.exp(initial)
    # Contiguous columns avoid strided reads. Only the current log variance and
    # scratch vector are needed. Average variances before scaling to decimal units.
    for i, z in enumerate(np.ascontiguousarray(shocks[:, :-1].T), start=1):
        np.abs(z, out=work)
        work -= center
        work *= alpha
        work += omega
        work += gamma * z
        log_var *= beta
        log_var += work
        np.exp(log_var, out=work)
        result[i] = work.mean()
    return result / 10000


@lru_cache(maxsize=8)
def _fit(returns_bytes):
    returns = np.frombuffer(returns_bytes, dtype=np.float64)
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter('always')
        model = arch_model(returns, mean='Zero', vol='EGARCH', p=1, o=1, q=1,
                           dist='normal', rescale=False)
        fitted = model.fit(disp='off', options={'maxiter': 2000})
        if fitted.convergence_flag != 0:
            raise ValueError('EGARCH optimizer did not converge.')
        parameters = fitted.params
        if not np.isfinite(parameters).all() or not 0 <= parameters['beta[1]'] < 1:
            raise ValueError('EGARCH parameters failed stability checks.')
        rng = np.random.default_rng(SEED)
        shocks = rng.standard_normal((SIMULATIONS, HORIZON_CAP))
        try:
            with np.errstate(over='raise', invalid='raise', divide='raise'):
                variance = _project(fitted, shocks)
        except (FloatingPointError, OverflowError) as exc:
            raise ValueError('EGARCH produced an invalid variance path.') from exc
    if not np.isfinite(variance).all() or (variance <= 0).any():
        raise ValueError('EGARCH produced an invalid variance path.')
    variance.setflags(write=False)
    notes = sorted({type(w.message).__name__ for w in caught})
    return variance, '; '.join(notes) or 'Ready'


def fit_egarch(frame):
    data = validate_ohlc(frame).tail(TRAINING_RETURNS + 1)
    returns = 100 * np.log(data.Close / data.Close.shift()).dropna()
    if len(returns) < MIN_RETURNS:
        raise ValueError(f'EGARCH requires at least {MIN_RETURNS} completed daily returns.')
    if returns.std() < 1e-8:
        raise ValueError('EGARCH cannot fit constant returns.')
    variance, status = _fit(np.ascontiguousarray(returns, dtype=np.float64).tobytes())
    return variance.copy(), status, len(returns)
