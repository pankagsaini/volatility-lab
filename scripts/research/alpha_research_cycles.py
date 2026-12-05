"""Run gated development cycles. Holdout requires an explicit saved finalist manifest."""

import argparse
from dataclasses import asdict, replace
import json
from pathlib import Path
import sys
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.research.alpha_research_replay import BASES, TICKS, Candidate, Tape, run


def metrics(frame, tick):
    closed = frame[frame.status == "closed"].copy()
    net = "net" + str(tick)
    if net not in closed:
        closed[net] = np.nan
    usable = closed.dropna(subset=[net])
    daily = usable.groupby("day")[net].sum()
    positive = daily[daily > 0]
    negative = daily[daily < 0]
    total = float(daily.sum())
    equity = usable.groupby("exit_day")[net].sum().cumsum() if len(usable) else pd.Series(dtype=float)
    peak = equity.cummax().clip(lower=0)
    return dict(
        attempts=len(frame),
        trades=len(usable),
        days=len(daily),
        unresolved=int(frame.status.str.startswith("unresolved").sum()),
        unfillable=len(closed) - len(usable),
        known_regimes=usable.loc[usable.regime != "Unknown", "regime"].nunique(),
        regime_identified_days=usable.loc[usable.regime != "Unknown", "day"].nunique(),
        win_pct=100 * (daily > 0).mean(),
        avg_win=positive.mean(),
        avg_loss=negative.mean(),
        gross=usable.gross.sum() if len(usable) else 0,
        fees=usable["fees" + str(tick)].sum() if len(usable) else 0,
        slippage=usable["slip" + str(tick)].sum() if len(usable) else 0,
        net=total,
        expectancy=daily.mean(),
        pf=positive.sum() / -negative.sum() if len(negative) else np.nan,
        closed_drawdown=(peak - equity).max(),
        drawdown=np.nan,  # Candle-only research has no continuous executable liquidation path.
        execution_evidence="candle_marks",
        worst=daily.min(),
        without_best=total - daily.max(),
    )


def sufficient(row):
    return (
        row.get("execution_evidence") == "timestamped_L1"
        and row.get("unresolved") == 0 and row.get("unfillable") == 0
        and row["regime_identified_days"] >= 30
        and row["known_regimes"] >= 2
        and row["without_best"] >= 0
        and row["net"] > 0
        and row["pf"] >= 1.25
    )


def main():
    args = argparse.ArgumentParser()
    args.add_argument("folder", type=Path)
    args.add_argument("features", type=Path)
    args.add_argument("out", type=Path)
    args.add_argument("--finalists", type=Path)
    a = args.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    configs = [Candidate(**c) for c in json.loads(a.finalists.read_text())] if a.finalists else BASES
    if not configs:
        print("No qualified candidates. Holdout not opened.")
        return
    features = pd.read_csv(a.features)
    splits = ("holdout",) if a.finalists else ("train", "validation")
    tapes = [Tape(a.folder, features, s) for s in ("NIFTY", "BANKNIFTY")]
    events = []
    overview = []
    breakdown = []
    paired = []
    statuses = []
    stresses = []
    finalists = []

    def evaluate(c):
        for split in splits:
            rows = pd.DataFrame([row for tape in tapes for row in run(tape, c, split)])
            if rows.empty:
                raise ValueError("Missing evaluation dates")
            key = dict(strategy=c.name, factor=c.factor, split=split)
            for status, n in rows.status.value_counts().items():
                statuses.append(dict(**key, status=status, count=n))
            for tick in TICKS:
                overview.append(dict(**key, ticks=tick, **metrics(rows, tick)))
            events.append(rows[~rows.status.isin(["dte", "signal", "missing_atm", "missing_signal"])])
            if c.factor != 1:
                continue
            for col in ("symbol", "regime", "trend"):
                for label, sub in rows.groupby(col):
                    breakdown.append(dict(**key, partition=col, label=label, **metrics(sub, 2)))
            for year in sorted(rows.day.str[:4].unique()):
                sub = rows[rows.day.str[:4] != year]
                breakdown.append(dict(**key, partition="omit_year", label=year, **metrics(sub, 2)))
            if "net2" in rows:
                cross = rows.pivot(index="day", columns="symbol", values="net2").reindex(columns=["NIFTY", "BANKNIFTY"])
                both = cross.dropna()
                active = cross.dropna(how="all").fillna(0)
                paired.append(
                    dict(
                        **key,
                        shared_days=len(both),
                        active_days=len(active),
                        shared_correlation=both.corr().iloc[0, 1] if len(both) >= 3 else np.nan,
                        active_correlation=active.corr().iloc[0, 1] if len(active) >= 3 else np.nan,
                    )
                )

    def result(c, split, factor=1):
        return next(
            row
            for row in overview
            if row["strategy"] == c.name and row["split"] == split and row["ticks"] == 2 and row["factor"] == factor
        )

    if a.finalists and (a.out / "metrics.csv").exists():
        raise FileExistsError("Final verification already recorded in this output directory")
    for c in configs:
        evaluate(c)
        if a.finalists:
            for scale in (0.85, 1.15):
                evaluate(replace(c, factor=scale))
    if not a.finalists:
        survivors = [
            c
            for c in configs
            if result(c, "train")["net"] > 0
            and result(c, "validation")["net"] > 0
            and result(c, "validation")["pf"] >= 1.25
        ]
        advanced = []
        for c in survivors:
            # A skew vertical already uses minimal geometry. Repeating it would duplicate evidence.
            geometries = ["original"] if c.family in ("skew", "curvature") else ["original", "alternative"]
            for geometry in geometries:
                for target in (False, True):
                    variant = replace(c, geometry=geometry, target=target)
                    if variant != c:
                        evaluate(variant)
                    if (
                        result(variant, "train")["net"] > 0
                        and result(variant, "validation")["net"] > 0
                        and result(variant, "validation")["pf"] >= 1.25
                    ):
                        advanced.append(variant)
        # Measure neighborhood sensitivity for every baseline, including rejected controls.
        for c in dict.fromkeys(list(configs) + advanced):
            for scale in (0.85, 1.15):
                evaluate(replace(c, factor=scale))
            stable = all(result(c, "validation", scale)["net"] > 0 for scale in (0.85, 1.0, 1.15))
            admitted = c in advanced and stable and sufficient(result(c, "validation"))
            stresses.append(
                dict(
                    strategy=c.name,
                    cycle4_eligible=c in survivors,
                    cycle4_pass=c in advanced,
                    stable=stable,
                    finalist=admitted,
                )
            )
            if admitted:
                finalists.append(asdict(c))
        (a.out / "finalists.json").write_text(json.dumps(finalists, indent=2))
        pd.DataFrame(stresses).to_csv(a.out / "gates.csv", index=False)
    pd.DataFrame(overview).to_csv(a.out / "metrics.csv", index=False)
    pd.DataFrame(statuses).to_csv(a.out / "coverage.csv", index=False)
    pd.DataFrame(breakdown).to_csv(a.out / "partitions.csv", index=False)
    pd.DataFrame(paired).to_csv(a.out / "correlations.csv", index=False)
    evidence = pd.concat(events, ignore_index=True)
    evidence.to_csv(a.out / "trades.csv.gz", index=False)
    closed = evidence[evidence.status == "closed"].dropna(subset=["net2"])
    days = closed.groupby(["strategy", "factor", "split", "day"], as_index=False).agg(
        trades=("net2", "count"),
        gross=("gross", "sum"),
        fees=("fees2", "sum"),
        slippage=("slip2", "sum"),
        net=("net2", "sum"),
    )
    days.to_csv(a.out / "risk-days.csv.gz", index=False)
    print("Wrote", a.out, "Finalists:", finalists)


if __name__ == "__main__":
    main()
