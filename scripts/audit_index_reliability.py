"""Replay completed closes for one secondary index against the published research desk."""
import argparse
from datetime import date
from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.publish_index_research import KEYS, daily_frame
from scripts.public_artifact import fetch_json
from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR  # noqa: E402
from volatility_lab.core.market_calendar import session_window
from volatility_lab.forecasting.expiry_forecast import TermStructureForecast


def audit(symbol, through, archive):
    entry = fetch_json("index-research.json", 12_000_000)["indices"][symbol]
    frame = daily_frame(symbol, through, archive)
    returns = np.log(frame.Close).diff()
    history = {r[0]: r for r in entry["series"] if r[0] <= str(through)}
    for horizon, column in [(10, 2), (30, 4)]:
        hv = (returns.rolling(horizon).std(ddof=1) * (TRADING_SESSIONS_PER_YEAR**.5) * 100)
        error = max(abs(hv[i]-history[d][column]) for i, d in enumerate(frame.Date) if d in history)
        print(f"{symbol} HV{horizon}: {len(history)} dates, max absolute difference {error:.6f} pp")
        assert error <= .000051
    train = frame.Date.iloc[-1]
    if entry["forecast"]["training_through"] == train:
        engine = TermStructureForecast(frame, session_window(train)[1])
        for point in entry["forecast"]["expiries"]:
            ref = engine.for_expiry(point["expiry"])
            assert ref["Trading sessions"] == point["sessions"] and ref["Training returns"] == point["training_returns"]
            assert abs(ref["EGARCH expiry RV"] - point["egarch"]) < .00001
        print(symbol, len(entry["forecast"]["expiries"]), "published forecasts reproduced")
    # Same ten origins for both horizons. The outcome windows for any one horizon never overlap.
    errors = {5: [], 20: []}
    origins = list(range(len(frame)-201, len(frame)-20, 20))
    for i in origins:
        assert i >= 500
        model = TermStructureForecast(frame.iloc[:i+1], session_window(frame.Date[i])[1])
        prior = float(returns.iloc[i-29:i+1].std() * np.sqrt(TRADING_SESSIONS_PER_YEAR) * 100)
        for horizon, rows in errors.items():
            forecast = model.for_expiry(frame.Date[i+horizon])
            assert forecast["Training through"] == frame.Date[i] and forecast["Trading sessions"] == horizon
            realized = np.sqrt(TRADING_SESSIONS_PER_YEAR * np.mean(returns.iloc[i+1:i+1+horizon] ** 2)) * 100
            value = forecast["EGARCH expiry RV"]
            assert np.isfinite(value) and np.isfinite(realized)
            rows.append((value-realized, prior-realized))
    print("Origin range", frame.Date[origins[0]], frame.Date[origins[-1]])
    for horizon, rows in errors.items():
        mae, baseline = np.abs(rows).mean(axis=0)
        print(f"{symbol} {horizon} sessions, {len(rows)} origins: EGARCH MAE {mae:.2f} pp; HV30 MAE {baseline:.2f} pp")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", choices=KEYS)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--archive", type=Path)
    args = parser.parse_args()
    audit(args.symbol, args.through, args.archive)
