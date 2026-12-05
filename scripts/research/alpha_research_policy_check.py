"""Compare the paper worker's intraday fractional DTE to the archive's date-bucket DTE."""

from pathlib import Path
import argparse
import sys
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.research.alpha_research_replay import BASES, TICKS, Tape, run
from scripts.research.alpha_research_cycles import metrics


def compare(folder, features, out):
    rows = []
    fs = pd.read_csv(features)
    tapes = [Tape(folder, fs, s) for s in ("NIFTY", "BANKNIFTY")]
    for tape in tapes:
        for (_, minute), x in tape.sessions.items():
            x["dte"] += (930 - minute) / 1440
    for c in BASES:
        if c.family not in ("S1", "S2", "S4", "S5"):
            continue
        for split in ("train", "validation"):
            frame = pd.DataFrame(row for tape in tapes for row in run(tape, c, split))
            rows.extend(dict(strategy=c.name, split=split, ticks=t, **metrics(frame, t)) for t in TICKS)
    pd.DataFrame(rows).to_csv(out, index=False)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    for arg in ("folder", "features", "out"):
        p.add_argument(arg, type=Path)
    compare(**vars(p.parse_args()))
