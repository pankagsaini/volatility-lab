"""Audit the frozen outputs without replaying any strategy or reopening a split."""

from pathlib import Path
import argparse
import json
import sys
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.research.alpha_research_replay import Candidate
from scripts.research.alpha_research_cycles import metrics, sufficient


def main(folder):
    for root in (folder, folder / "holdout"):
        ledger = pd.read_csv(root / "trades.csv.gz")
        data = pd.read_csv(root / "metrics.csv")
        known, eligible = [], []
        for row in data.itertuples(index=False):
            sample = ledger[
                (ledger.strategy == row.strategy)
                & (ledger.factor == row.factor)
                & (ledger.split == row.split)
            ]
            # Recompute on the complete ledger. A CSV flag or diagnostic
            # manifest cannot turn candle marks into executable observations.
            eligible.append(not sample.empty and sufficient(metrics(sample, row.ticks)))
            closed = sample[(sample.status == "closed") & sample["net" + str(row.ticks)].notna()]
            labels = closed[closed.regime.isin(["Low", "Typical", "Elevated"])]
            known.append(labels.day.nunique())
        data["regime_identified_days"] = known
        data["execution_qualified"] = eligible
        data["strict_risk_gate"] = (
            data.execution_qualified & (data.regime_identified_days >= 30)
            & (data.known_regimes >= 2)
            & (data.pf >= 1.25)
            & (data.net > 0)
            & (data.without_best >= 0)
        )
        data.to_csv(root / "metrics.csv", index=False)
        if root == folder:
            base = ledger[(ledger.factor == 1) & (ledger.status == "closed") & ledger.net2.notna()]
            paired = []
            for family in ("S1", "S2", "S4"):
                a = base[base.strategy == family + "-day-original-clock"]
                b = base[base.strategy == family + "-carry-original-clock"]
                matched = a.merge(
                    b, on=["symbol", "day", "expiry", "split", "legs", "entry_marks"], suffixes=("_day", "_carry")
                )
                for split, g in matched.groupby("split"):
                    paired.append(
                        dict(
                            family=family,
                            split=split,
                            trades=len(g),
                            days=g.day.nunique(),
                            net_day=g.net2_day.sum(),
                            net_carry=g.net2_carry.sum(),
                        )
                    )
            pd.DataFrame(paired).to_csv(root / "matched-horizons.csv", index=False)
            gates = pd.read_csv(root / "gates.csv")
            validation = data.query("factor==1 and ticks==2 and split=='validation'").set_index("strategy")
            strict = validation.strict_risk_gate & validation.execution_qualified
            gates["strict_validation_pass"] = gates.strategy.map(strict).eq(True)
            if "holdout_diagnostic_run" not in gates:
                gates["holdout_diagnostic_run"] = gates.finalist
            registered = root / "finalists.json"
            diagnostic = root / "diagnostic-manifest.json"
            if not diagnostic.exists():
                diagnostic.write_bytes(registered.read_bytes())
            # A review can remove an existing selection, never admit a diagnostic.
            prior = json.loads(registered.read_text())
            names = {Candidate(**c).name for c in prior}
            gates["finalist"] = (gates.strict_validation_pass & gates.cycle4_pass.eq(True)
                                 & gates.stable.eq(True) & gates.finalist.eq(True) & gates.strategy.isin(names))
            admitted = set(gates.loc[gates.finalist, "strategy"])
            finalists = [c for c in prior if Candidate(**c).name in admitted]
            gates.to_csv(root / "gates.csv", index=False)
            registered.write_text(json.dumps(finalists, indent=2))
            # Checkpoint signs in chronological validation blocks, holding all rules fixed.
            sub = ledger[(ledger.factor == 1) & (ledger.status == "closed") & ledger.net2.notna()].copy()
            sub["half_year"] = sub.day.str[:4] + "-H" + np.where(sub.day.str[5:7].astype(int) <= 6, "1", "2")
            blocks = sub.groupby(["strategy", "split", "half_year"], as_index=False).agg(
                trades=("day", "size"), days=("day", "nunique"), net=("net2", "sum")
            )
            blocks.to_csv(root / "chronological-blocks.csv", index=False)
            folds = []
            for strategy, group in sub.groupby("strategy"):
                for boundary in pd.date_range("2023-01-01", "2025-07-01", freq="6MS"):
                    first = boundary.date().isoformat()
                    end = min("2025-09-30", (boundary + pd.DateOffset(months=6, days=-1)).date().isoformat())
                    prior = group[group.exit_day < first].groupby("day").net2.sum()
                    future = group[(group.day >= first) & (group.exit_day <= end)].groupby("day").net2.sum()
                    folds.append(
                        dict(
                            strategy=strategy,
                            origin=first,
                            end=end,
                            prior_days=len(prior),
                            prior_net=prior.sum(),
                            forward_days=len(future),
                            forward_net=future.sum(),
                        )
                    )
            pd.DataFrame(folds).to_csv(root / "anchored-folds.csv", index=False)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("folder", type=Path)
    main(p.parse_args().folder)
