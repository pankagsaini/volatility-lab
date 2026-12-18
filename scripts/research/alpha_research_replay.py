"""Fixed-numeric-strike rolling-series replay. All prices are observed candle proxies."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
import math
import sys

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.research.alpha_research_calendar import contract_reference, front_next, session_before_or_on, units
from scripts.rebuild_backtest_archive import GEOMETRY
from volatility_lab.backtest.broker_charges import charge
from volatility_lab.core.freeze_policy import RULES
from volatility_lab.forecasting.term_structure import compute_forward_vol
from volatility_lab.pricing.option_math import bsm_greeks

SPLITS = {
    "train": ("2021-11-27", "2024-06-30"),
    "validation": ("2024-07-01", "2025-09-30"),
    "holdout": ("2025-10-01", "2026-11-27"),
}
TICKS = (0, 1, 2, 5)


@dataclass(frozen=True)
class Candidate:
    family: str
    horizon: str = "day"
    geometry: str = "original"
    target: bool = False
    factor: float = 1.0

    @property
    def name(self):
        return "-".join([self.family, self.horizon, self.geometry, "target" if self.target else "clock"])


BASES = [Candidate(s, h) for s in ("S1", "S2", "S4") for h in ("day", "carry")]
BASES += [Candidate(s) for s in ("S5", "forecast-short", "forecast-long", "calendar", "skew", "curvature")]


def choose_strikes(rows, side, years):
    """Legacy zero-rate spot delta for the original candle study only."""
    if not np.isfinite(years) or years <= 0:
        return np.nan, {}
    valid = [r for r in rows if r.side == side
             and all(np.isfinite(v) and v > 0 for v in (r.spot, r.iv, r.strike, r.volume))]
    if not valid:
        return np.nan, {}
    iv = np.array([r.iv for r in valid])
    k = np.array([r.strike for r in valid])
    delta = np.abs(bsm_greeks([r.spot for r in valid], k, years, 0.0, iv / 100, side)["delta"])
    # As in delta_iv_details, average equal-delta IVs and interpolate only between observed deltas.
    axis, inverse = np.unique(delta, return_inverse=True)
    surface = np.bincount(inverse, weights=iv) / np.bincount(inverse)
    iv25 = np.interp(0.25, axis, surface) if axis[0] <= 0.25 <= axis[-1] else np.nan
    strikes = {}
    for target in (0.25, 0.10):
        i = int(np.argmin(abs(delta - target)))
        if abs(delta[i] - target) <= 0.05:
            strikes[target] = k[i]
    return iv25, strikes


class Tape:
    def __init__(self, folder, features, symbol):
        files = sorted(folder.glob(symbol + "_*.csv.gz"))
        data = pd.concat([pd.read_csv(f) for f in files], ignore_index=True)
        key = ["day", "minute", "ordinal", "side", "strike"]
        data = data.sort_values("offset", key=abs).drop_duplicates(key + ["open", "close", "iv", "spot", "volume"])
        data = data.drop_duplicates(key, keep=False)
        self.bars = defaultdict(dict)
        for r in data.itertuples(index=False):
            self.bars[r.day, r.minute][r.ordinal, r.side, r.strike] = r
        self.symbol = symbol
        self.sessions = {}
        listed = set(contract_reference()[0].get(symbol, ()))
        features = features[features.symbol == symbol]
        for f in features.itertuples(index=False):
            if not f.as_of < f.day:
                raise ValueError("Non-prior underlying feature")
            day = date.fromisoformat(f.day)
            ex, ex2 = front_next(symbol, day)
            for minute in (560, 565):
                observed = self.bars.get((f.day, minute - 2), {})
                context = self.context(f, minute, observed, day, ex, ex2)
                context.update(front_listed=ex in listed, back_listed=ex2 in listed)
                self.sessions[f.day, minute] = context

    def context(self, f, minute, rows, day, ex, ex2):
        dte = (ex - day).days

        def atm(ordinal):
            pair = [r for r in rows.values() if r.ordinal == ordinal and r.offset == 0 and r.volume > 0 and r.iv > 0]
            if len(pair) == 2 and pair[0].strike == pair[1].strike:
                return pair[0].strike, (pair[0].iv + pair[1].iv) / 2
            return None, np.nan

        strike, iv = atm(1)
        _, next_iv = atm(2)
        t = dte + (930 - (minute - 2)) / 1440
        front = [r for r in rows.values() if r.ordinal == 1]
        call, ck = choose_strikes(front, "CE", t / 365)
        put, pk = choose_strikes(front, "PE", t / 365)
        forward, _ = compute_forward_vol(iv, t, next_iv, t + (ex2 - ex).days)
        return dict(
            day=day,
            dte=dte,
            expiry=ex,
            back=ex2,
            atm=strike,
            iv=iv,
            slope=iv - next_iv,
            forward=forward,
            rr=put - call,
            bf=(put + call) / 2 - iv,
            CE=ck,
            PE=pk,
            vrp=iv - f.hv,
            hv30=f.hv,
            garch=f.garch,
            egarch=f.egarch,
            har=f.har,
            regime=f.regime,
            trend=f.trend,
        )

    def prices(self, day, minute, legs):
        bars = self.bars.get((day, minute), {})
        values = [bars.get((ordinal, side, k)) for ordinal, side, k, q in legs]
        if any(r is None or r.volume <= 0 or not math.isfinite(r.close) or r.close <= 0 for r in values):
            return None
        return np.array([r.close for r in values])


def accepts(c, x):
    f, factor = c.family, c.factor
    if not x["front_listed"] or (f == "calendar" and not x["back_listed"]):
        return "unverified_expiry"
    if x["atm"] is None:
        return "missing_atm"
    if f in RULES:
        low, high = RULES[f]["dte"]
        if not low <= x["dte"] <= high:
            return "dte"
        primary = "rr25" if f == "S4" else "vrp"
        for key, (lo, hi) in RULES[f]["filters"].items():
            v = x["rr" if key == "rr25" else key]
            if not np.isfinite(v):
                return "missing_signal"
            if key == primary:
                if f == "S2":
                    hi *= factor
                else:
                    lo *= factor
            if not lo <= v <= hi:
                return "signal"
        return "eligible"
    if not 2 <= x["dte"] <= 10:
        return "dte"
    iv = x["iv"]
    if f.startswith("forecast"):
        values = [x[k] for k in ("garch", "egarch", "har")]
        if not all(np.isfinite(values)):
            return "missing_signal"
        if f == "forecast-short":
            ok = iv - max(values[:2]) >= 2 * factor and iv > values[2] and x["regime"] in ("Typical", "Low")
        else:
            ok = min(values[:2]) - iv >= 1.5 * factor and iv < values[2]
    elif f == "calendar":
        if not np.isfinite(x["slope"]):
            return "missing_signal"
        ok = x["slope"] >= 2 * factor and np.isfinite(x["forward"])
    else:
        if not np.isfinite(x["rr"] + x["bf"] + x["vrp"]):
            return "missing_signal"
        ok = x["rr"] >= 2.5 * factor and x["vrp"] >= 1
        if f == "curvature":
            ok = ok and x["bf"] > 0
    return "eligible" if ok else "signal"


def basket(c, x, symbol):
    k = x["atm"]
    step = 50 if symbol == "NIFTY" else 100
    if c.geometry == "original" and c.family in GEOMETRY[symbol]:
        return [(1, side, k + offset, sign * n) for sign, side, offset, n in GEOMETRY[symbol][c.family]]
    if c.family == "calendar":
        strike = k + (step if c.geometry != "original" else 0)
        return [(1, "CE", strike, -1), (2, "CE", strike, 1)]
    if c.family in ("S2", "forecast-long"):
        offset = step if c.geometry != "original" else 0
        return [(1, "PE", k - offset, 1), (1, "CE", k + offset, 1)]
    sides = ["PE", "CE"] if c.family == "forecast-short" and c.geometry == "original" else ["PE"]
    legs = []
    for side in sides:
        strikes = x[side]
        if len(strikes) != 2:
            return []
        short, wing = strikes[0.25], strikes[0.10]
        if (wing - short) * (1 if side == "CE" else -1) <= 0:
            return []
        legs.extend([(1, side, short, -1), (1, side, wing, 1)])
    return legs


def costs(day, end, p0, p1, q, ticks):
    sign = np.sign(q)
    s = 0.05 * ticks
    # Selling below the minimum tick is unfillable under this stress convention.
    price0, price1 = p0 + s * sign, p1 - s * sign
    if min(*price0, *price1) < 0.05 - 1e-8:
        return np.nan, np.nan, np.nan
    fees = sum(
        sum(charge(d, "opt", float(p), int(abs(qty)), "buy" if qty > 0 else "sell").values())
        for d, prices, quantities in ((day, price0, q), (end, price1, -q))
        for p, qty in zip(prices, quantities)
    )
    slip = 2 * s * sum(abs(q))
    return fees, slip, float(q @ (p1 - p0) - fees - slip)


def run(tape, candidate, split):
    records = []
    start, end = SPLITS[split]
    minute = 565 if candidate.family in ("S2", "forecast-long") else 560
    busy = ""
    pending_exit = None
    for (day, m), x in sorted(tape.sessions.items()):
        if m != minute or not start <= day <= end:
            continue
        row = dict(
            strategy=candidate.name,
            factor=candidate.factor,
            split=split,
            symbol=tape.symbol,
            day=day,
            regime=x["regime"],
            trend=x["trend"],
            expiry=x["expiry"].isoformat(),
            rr=x["rr"],
            bf=x["bf"],
        )
        records.append(row)
        row["status"] = accepts(candidate, x)
        if row["status"] != "eligible":
            continue
        if pending_exit is not None:
            row.update(status="prior_position_open", open_since=pending_exit)
            continue
        if day <= busy:
            row["status"] = "overlap"
            continue
        deadline = x["day"]
        if candidate.horizon == "carry":
            deadline = session_before_or_on(min(x["day"] + timedelta(days=5), x["expiry"] - timedelta(days=1)))
        if deadline.isoformat() > end:
            row["status"] = "split_boundary"
            continue
        legs = basket(candidate, x, tape.symbol)
        lot = units(tape.symbol, x["expiry"])
        if not legs or not lot or (any(l[0] == 2 for l in legs) and units(tape.symbol, x["back"]) != lot):
            row["status"] = "missing_geometry_or_lot"
            continue
        p0 = tape.prices(day, minute, legs)
        if p0 is None:
            row["status"] = "missing_entry"
            continue
        busy = deadline.isoformat()
        q = np.array([lot * n for _, _, _, n in legs])
        row.update(
            legs="|".join(f"{o}/{s}/{k:g}/{n}" for o, s, k, n in legs),
            lot=lot,
            entry_minute=minute,
            entry_marks="|".join(map(str, p0)),
            exit_day=busy,
        )
        exit_min = 915
        if candidate.target:
            mid = tape.prices(day, 750, legs)
            if mid is None:
                pending_exit = day
                row["status"] = "unresolved_target_check"
                continue
            if q @ (mid - p0) >= 0.25 * abs(q @ p0):
                busy = day
                exit_min = 752
        row.update(exit_day=busy, exit_minute=exit_min)
        p1 = tape.prices(busy, exit_min, legs)
        if p1 is None:
            pending_exit = day
            row["status"] = "unresolved_exit"
            continue
        row.update(status="closed", gross=q @ (p1 - p0), exit_marks="|".join(map(str, p1)))
        for tick in TICKS:
            row[f"fees{tick}"], row[f"slip{tick}"], row[f"net{tick}"] = costs(day, busy, p0, p1, q, tick)
    return records
