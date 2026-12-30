"""Export 0DTE calibrations from the private expiry walk-forward research's session arrays."""
import argparse
from datetime import date
import json
from pathlib import Path

import numpy as np
from scipy import ndimage, optimize, stats

METHODS = {
    "NIFTY": "expiry_profile", "BANKNIFTY": "egarch", "SENSEX": "expiry_profile",
    "FINNIFTY": "egarch", "MIDCPNIFTY": "egarch",
}
MINUTES = 375
DF = 8
CAP = 8


def shock_distribution():
    # Split at zero, where the absolute shock has a kink. Retain clipped tail masses.
    nodes, weights = np.polynomial.legendre.leggauss(96)
    positive = (nodes + 1) * CAP / 2
    scale = np.sqrt((DF - 2) / DF)
    density = stats.t.pdf(positive / scale, DF) / scale
    mass = weights * CAP / 2 * density
    tail = stats.t.sf(CAP / scale, DF)
    return np.r_[positive, -positive, -CAP, CAP], np.r_[mass, mass, tail, tail]


def fit_egarch(samples, center):
    # Each row is a regular session, with an independent opening variance state.
    # Vectorize across dates and differentiate the Student-t log likelihood.
    def objective(params):
        mu, alpha, gamma, beta = params
        h = np.full(len(samples), mu)
        derivative = np.zeros((4, len(samples)))
        derivative[0] = 1
        loss = 0.0
        gradient = np.zeros(4)
        for obs in samples.T:
            z = obs * np.exp(-0.5 * h)
            z2 = z * z
            loss += (.5 * h + .5 * (DF + 1) * np.log1p(z2 / (DF - 2))).sum()
            gradient += derivative @ (.5 * (1 - (DF + 1) * z2 / (DF - 2 + z2)))
            clipped = np.clip(z, -CAP, CAP)
            mag = np.abs(clipped) - center
            slope = beta - .5 * (alpha * np.abs(clipped) + gamma * clipped) * (np.abs(z) < CAP)
            derivative *= slope
            derivative[0] += 1 - beta
            derivative[1] += mag
            derivative[2] += clipped
            derivative[3] += h - mu
            h = mu + beta * (h - mu) + alpha * mag + gamma * clipped
            derivative[:, np.abs(h) > 25] = 0
            h = np.clip(h, -25, 25)
        return loss / samples.size, gradient / samples.size

    result = optimize.minimize(objective, [0, .1, -.03, .94], jac=True, method="L-BFGS-B",
                               bounds=[(-2, 2), (.001, .45), (-.25, .25), (.05, .995)],
                               options={"ftol": 1e-8, "gtol": 3e-5, "maxiter": 100})
    if not result.success:
        raise ValueError(f"EGARCH fit failed: {result.message}")
    return result.x


def calibrate(symbol, dates, returns, expiry):
    if (returns.shape != (len(dates), MINUTES) or expiry.shape != dates.shape
            or expiry.dtype != bool or not np.isfinite(returns).all()
            or not np.all(dates[1:] > dates[:-1]) or len(dates) < 252):
        raise ValueError(f"{symbol}: invalid session history")
    recent_expiries = np.flatnonzero(expiry)[-52:]
    if len(recent_expiries) < 12:
        raise ValueError(f"{symbol}: insufficient complete expiry sessions")
    method = METHODS[symbol]
    idx = recent_expiries if method == "expiry_profile" else np.arange(len(dates) - 252, len(dates))
    out = {"method": method, "through": str(dates[idx[-1]]), "sessions": len(idx)}
    sample = returns[idx]
    if method == "expiry_profile":
        out["variance"] = np.mean(sample ** 2, axis=0).tolist()
        return out

    def profile(rows):
        return np.maximum(.01, ndimage.gaussian_filter1d(np.mean(rows ** 2, axis=0), 2, mode="nearest"))

    marked = expiry[idx]
    if not marked.any():
        raise ValueError(f"{symbol}: no expiries in training window")
    base = profile(sample)
    typical = (marked.sum() * profile(sample[marked]) + 10 * base) / (marked.sum() + 10)
    z, weights = shock_distribution()
    center = np.abs(z) @ weights
    params = fit_egarch(sample / np.sqrt(np.where(marked[:, None], typical, base)), center)
    _, alpha, gamma, beta = params
    shock = alpha * (np.abs(z) - center) + gamma * z
    factors = np.log(np.exp(np.outer(beta ** np.arange(MINUTES - 1), shock)) @ weights)
    out.update(variance=typical.tolist(), params=params.tolist(), center=center,
               log_adjustment=np.r_[0., np.cumsum(factors)].tolist())
    return out


def movement_profile(symbol, dates, returns, expiry):
    """Signed spot returns at equal clock minutes. No individual paths leave the study."""
    if (returns.shape != (len(dates), MINUTES) or dates.shape != expiry.shape
            or expiry.dtype != bool or not np.isfinite(returns).all()
            or not np.all(dates[1:] > dates[:-1])):
        raise ValueError("Invalid expiry history")
    # Avoid the former weekly contracts on today's monthly-only indices.
    keep = np.flatnonzero(expiry & (dates >= "2024-12-01"))[-52:]
    if len(keep) < 12:
        raise ValueError("Need at least twelve complete regular expiries")
    for day in dates[keep]:
        if date.fromisoformat(str(day)).weekday() >= 5:
            raise ValueError("Unexpected weekend expiry")
    paths = np.c_[np.zeros(len(keep)), np.cumsum(returns[keep], axis=1)] / 10000
    stats_by_horizon = {}
    for horizon in (5, 15, 30):
        windows = np.lib.stride_tricks.sliding_window_view(paths, horizon + 1, axis=1)
        moves = np.expm1(windows - windows[:, :, :1])
        quantiles = np.quantile(moves[:, :, -1], [.10, .25, .50, .75, .90], axis=0)
        # Include the starting zero in both excursions. Unit = one millionth of spot.
        summary = np.vstack([quantiles, np.median(moves.max(axis=2), axis=0),
                             np.median(-moves.min(axis=2), axis=0)])
        if not np.isfinite(summary).all() or np.abs(summary).max() > 1:
            raise ValueError("Invalid spot path")
        stats_by_horizon[str(horizon)] = np.rint(summary.T * 1_000_000).astype(int).tolist()
    return {"symbol": symbol, "first": str(dates[keep[0]]), "through": str(dates[keep[-1]]),
            "sessions": len(keep), "ppm": stats_by_horizon}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("research_dir", type=Path, help="Directory with the five verified <symbol>.npz files")
    parser.add_argument("--through", type=date.fromisoformat, required=True, help="Last completed input date")
    parser.add_argument("--output", type=Path, default=Path("docs/expiry-volatility-models.json"))
    args = parser.parse_args()
    indices, movements = {}, {}
    for symbol in METHODS:
        with np.load(args.research_dir / f"{symbol}.npz", allow_pickle=False) as data:
            dates = data["dates"]
            include = dates <= str(args.through)
            indices[symbol] = calibrate(symbol, dates[include], data["r"][include], data["exp"][include])
            movements[symbol] = movement_profile(symbol, dates[include], data["r"][include], data["exp"][include])
    output = args.output.with_suffix(".tmp")
    output.write_text(json.dumps({"schema": 1, "indices": indices, "movements": movements},
                                 separators=(",", ":"), allow_nan=False) + "\n",
                      encoding="utf-8")
    output.replace(args.output)


if __name__ == "__main__":
    main()
