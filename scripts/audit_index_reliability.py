"""Verify the desk's published forecasts, then score the shipped model against subsequent closes."""
import argparse
from datetime import date
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.daily_candle_history import validate
from scripts.publish_index_research import KEYS as SECONDARY, daily_frame
from scripts.public_artifact import fetch_json
from scripts.refresh_forecasts import KEYS as PRIMARY
from volatility_lab.core.conventions import TRADING_SESSIONS_PER_YEAR
from volatility_lab.core.market_calendar import session_window
from volatility_lab.forecasting.egarch import MIN_RETURNS
from volatility_lab.forecasting.expiry_forecast import TermStructureForecast


def audit(symbol, through, archive=None, published=None):
    def artifact(name, limit):
        return json.loads((published / name).read_bytes()) if published else fetch_json(name, limit)

    if symbol in PRIMARY:
        state = artifact("live_state.json", 4_000_000)
        forecast = state["forecasts"][symbol]
        name = symbol.lower() + "_one_year.csv"
        entry = validate(artifact("daily-candle-history.json", 4_000_000))["files"][name]
        frame = pd.read_csv(StringIO(entry["csv"]))
        frame = frame.loc[frame.Date <= str(through)].reset_index(drop=True)
        if forecast["training_through"] == str(through) and entry["sha256"] != state["sources"][name]:
            raise ValueError("Published forecast and candle hash disagree")
    else:
        entry = artifact("index-research.json", 12_000_000)["indices"][symbol]
        forecast = entry["forecast"]
        frame = daily_frame(symbol, through, archive)
        if forecast["training_through"] == str(through):
            csv = frame.tail(751).to_csv(index=False, lineterminator="\n")
            if sha256(csv.encode()).hexdigest() != entry["training_digest"]:
                raise ValueError("Published forecast and training candle hash disagree")
        historical = {row[0]: row for row in entry["series"] if row[0] <= str(through)}
        returns = np.log(frame.set_index("Date").Close).diff()
        for horizon, column in [(10, 2), (20, 3), (30, 4)]:
            hv = returns.rolling(horizon).std().dropna() * np.sqrt(TRADING_SESSIONS_PER_YEAR) * 100
            dates = sorted(set(historical).intersection(hv.index))
            if not dates:
                raise ValueError(f"No comparable HV{horizon} closes")
            error = max(abs(hv.loc[day] - historical[day][column]) for day in dates)
            if not error <= .000051:
                raise ValueError(f"Published HV{horizon} differs by {error} pp")
            print(f"{symbol} HV{horizon}, {len(dates)} dates, maximum difference {error:.6f} pp")
    if frame.empty or frame.Date.iloc[-1] != str(through):
        raise ValueError(f"Missing requested completed session {through}")
    if forecast["training_through"] == str(through):
        reproduce(symbol, frame, forecast)
    else:
        print(f"{symbol} publication trained through {forecast['training_through']}; only walk-forward scores apply to {through}.")
    return walk_forward(symbol, frame)


def reproduce(symbol, frame, forecast):
    train = frame.Date.iloc[-1]
    risk = forecast["closing_risk"]
    returns = np.log(frame.Close).diff()
    if risk["as_of"] != train:
        raise ValueError("Closing risk has a different training date")
    for horizon in (10, 20, 30):
        hv = returns.tail(horizon).std() * np.sqrt(TRADING_SESSIONS_PER_YEAR) * 100
        if not abs(hv - risk[f"hv{horizon}"]) <= .000051:
            raise ValueError(f"Closing HV{horizon} does not reproduce")
    engine = TermStructureForecast(frame, session_window(train)[1])
    differences = []
    for point in forecast["expiries"]:
        estimated = point.get("estimated_egarch") is not None
        value = point.get("estimated_egarch" if estimated else "egarch")
        if value is None:
            continue
        ref = engine.for_expiry(point["expiry"], estimate_calendar=estimated)
        error = abs(ref["EGARCH expiry RV"] - value)
        count = point["estimated_sessions" if estimated else "sessions"]
        if (point["training_through"] != train or ref["Trading sessions"] != count
                or ref["Training returns"] != point["training_returns"] or not error <= .00001):
            raise ValueError(f"{symbol} forecast for {point['expiry']} does not reproduce")
        differences.append(error)
    print(f"{symbol} {len(differences)} numeric forecasts reproduced, "
          f"{len(forecast['expiries']) - len(differences)} withheld, "
          f"max difference {max(differences, default=0):.8f} pp")


def walk_forward(symbol, frame):
    returns = np.log(frame.Close).diff()
    errors = {5: [], 20: []}
    origins = [i for i in range(len(frame) - 201, len(frame) - 20, 20) if i >= MIN_RETURNS]
    if not origins:
        raise ValueError("Insufficient matured forecast origins")
    for i in origins:
        origin = frame.Date.iloc[i]
        model = TermStructureForecast(frame.iloc[:i+1], session_window(origin)[1])
        hv30 = returns.iloc[i-29:i+1].std() * np.sqrt(TRADING_SESSIONS_PER_YEAR) * 100
        for horizon, rows in errors.items():
            forecast = model.for_expiry(frame.Date.iloc[i+horizon])
            if forecast["Training through"] != origin or forecast["Trading sessions"] != horizon:
                raise ValueError(f"Incomplete or misaligned observation window at {origin}")
            realized = np.sqrt(TRADING_SESSIONS_PER_YEAR * np.mean(returns.iloc[i+1:i+1+horizon] ** 2)) * 100
            values = np.array([forecast["EGARCH expiry RV"], hv30, forecast["EWMA expiry RV"]])
            if np.isfinite(values).all() and np.isfinite(realized):
                rows.append(np.abs(values - realized))
    print(f"{symbol} retrospective origins {frame.Date.iloc[origins[0]]} through {frame.Date.iloc[origins[-1]]}")
    for horizon, rows in errors.items():
        if not rows:
            raise ValueError(f"No scoreable {horizon}-session forecasts from {len(origins)} origins")
        egarch, hv30, ewma = np.mean(rows, axis=0)
        print(f"{symbol} {horizon} sessions, scored {len(rows)}/{len(origins)}, "
              f"MAE (pp) EGARCH {egarch:.2f}, HV30 {hv30:.2f}, EWMA {ewma:.2f}")
    return errors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol", choices=(*PRIMARY, *SECONDARY))
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--archive", type=Path, help="Verified secondary-index broker archive")
    parser.add_argument("--published", type=Path, help="Directory containing the dated public release to audit")
    args = parser.parse_args()
    audit(args.symbol, args.through, args.archive, args.published)
