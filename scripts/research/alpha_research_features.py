"""Strictly prior Dhan spot features. New fits use the lab's forecast implementations."""

from pathlib import Path
import argparse
import hashlib
import json
import sys
import warnings
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.research.alpha_research_extract import STAGING
from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR  # noqa: E402
from volatility_lab.research.experimental_models import har_forecast, candidate_forecasts
from volatility_lab.research.forecast_validation import ValidationConfig
from volatility_lab.forecasting.volatility_regime import classify
from volatility_lab.research.relative_value import _mid_rank_percentile


def features(symbol, until, *, fit_forecasts=True):
    folder = STAGING / "index-candles-1m"
    receipt = json.loads((folder / "verification.json").read_bytes())[symbol]
    path = folder / receipt["file"]
    if hashlib.sha256(path.read_bytes()).hexdigest() != receipt["sha256"]:
        raise ValueError("Spot archive revision changed")
    frame = pd.read_csv(path)
    # Dates after the split are never aggregated or fitted.
    frame = frame.loc[frame.timestamp_ist.str[:10] <= until].copy()
    frame["date"] = frame.timestamp_ist.str[:10]
    frame["clock"] = frame.timestamp_ist.str[11:16]
    frame = frame[frame.clock.between("09:15", "15:29")].sort_values("epoch_seconds")
    frame = frame.drop_duplicates().drop_duplicates("epoch_seconds", keep=False)
    frame = frame[
        (frame.low > 0)
        & (frame.low <= frame[["close", "open"]].min(axis=1))
        & (frame.high >= frame[["close", "open"]].max(axis=1))
    ]
    days = []
    for day, bars in frame.groupby("date", sort=True):
        if bars.clock.iloc[0] != "09:15" or bars.clock.iloc[-1] != "15:29":
            days.append((day, *[np.nan] * 5))
            continue
        grid = bars[bars.clock.str[-2:].astype(int) % 5 == 4]
        rv = np.nan
        if len(grid) == 75:
            returns = np.diff(np.log(np.r_[bars.open.iloc[0], grid.close]))
            rv = float(returns @ returns)
        days.append((day, bars.open.iloc[0], bars.high.max(), bars.low.min(), bars.close.iloc[-1], rv))
    df = pd.DataFrame(days, columns=["Date", "Open", "High", "Low", "Close", "RV"]).set_index("Date")
    r = np.log(df.Close).diff()
    hv = r.rolling(30).std() * np.sqrt(TRADING_SESSIONS_PER_YEAR) * 100
    results = []
    fitted_week = None
    model = {}
    for i, day in enumerate(df.index):
        if not i:
            continue
        prior = df.iloc[max(0, i - 250) : i]
        last = prior.index[-1]
        week = pd.Timestamp(day).isocalendar()[:2]
        if fit_forecasts and week != fitted_week:
            model = {}
            fitted_week = week
            history = prior.dropna(subset=["Close"])
            if len(history) >= 201 and (pd.Timestamp(day) - pd.Timestamp(last)).days <= 7:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    fitted = candidate_forecasts(history.reset_index(), ValidationConfig(horizons=(1, 5)))
                model = {name: np.sqrt(fitted[name, 5][0] * TRADING_SESSIONS_PER_YEAR) * 100 for name in ("GARCH", "EGARCH")}
        rv = prior.RV.to_numpy()
        try:
            har = np.sqrt(har_forecast(rv, 1) * TRADING_SESSIONS_PER_YEAR) * 100 if fit_forecasts else np.nan
        except ValueError:
            har = np.nan
        current = hv.iloc[i - 1]
        history = hv.iloc[: i - 1]
        history = history.loc[
            history.index >= (pd.Timestamp(last) - pd.DateOffset(years=1)).date().isoformat()
        ].dropna()
        rank = (
            _mid_rank_percentile(history, current)
            if len(history) >= 200 and (pd.Timestamp(last) - pd.Timestamp(history.index[0])).days >= 355
            else np.nan
        )
        regime = classify(rank) if np.isfinite(rank) else "Unknown"
        # Descriptive trend partition: absolute 20-day move vs one trailing 20-day sigma.
        path = r.iloc[max(0, i - 20) : i]
        trend = (
            "unknown"
            if len(path.dropna()) < 20
            else ("trend" if abs(path.sum()) > path.std() * np.sqrt(20) else "chop")
        )
        results.append(
            dict(
                day=day,
                symbol=symbol,
                hv=current,
                regime=regime,
                trend=trend,
                har=har,
                garch=model.get("GARCH"),
                egarch=model.get("EGARCH"),
                as_of=last,
            )
        )
    return pd.DataFrame(results)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("out", type=Path)
    p.add_argument("--until", default="2025-09-30")
    p.add_argument("--spot-only", action="store_true", help="Skip unused forecasts for surface-only finalists")
    a = p.parse_args()
    pd.concat([features(s, a.until, fit_forecasts=not a.spot_only) for s in ("NIFTY", "BANKNIFTY")]).to_csv(
        a.out, index=False
    )
