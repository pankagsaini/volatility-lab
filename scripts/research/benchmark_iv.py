"""Offline scalar/batch comparison using the Lab's dated futures-backed closing chains."""
from datetime import date
import json
from pathlib import Path
from statistics import median
from time import perf_counter

import numpy as np

from volatility_lab.pricing.option_math import _solve_black76_iv_scalar, solve_black76_iv_vec


def inputs():
    indices = json.loads((Path(__file__).resolve().parents[2] / 'docs/eod-chains.json').read_bytes())['indices']
    for record in indices.values():
        for expiry, chain in record["contracts"].items():
            if not chain["future"]:
                continue
            years = (date.fromisoformat(expiry) - date.fromisoformat(record["day"])).days / 365
            for k, ce, _, pe, _ in chain["strikes"]:
                for price, kind in ((ce, "CE"), (pe, "PE")):
                    yield price, chain["future"], k, years, record["rate"], kind


def measure(fn):
    elapsed = []
    for _ in range(5):
        start = perf_counter()
        result = fn()
        elapsed.append(1000 * (perf_counter() - start))
    return result, median(elapsed)


if __name__ == "__main__":
    rows = list(inputs())
    args = [np.asarray(a, dtype=str if i == 5 else float) for i, a in enumerate(zip(*rows))]
    old, scalar_ms = measure(lambda: np.array([_solve_black76_iv_scalar(*r) for r in zip(*args)]))
    new, batch_ms = measure(lambda: solve_black76_iv_vec(*args))
    np.testing.assert_allclose(old, new, atol=1e-8, rtol=1e-8, equal_nan=True)
    print(json.dumps(dict(quotes=len(rows), solved=int(np.isfinite(old).sum()), scalar_ms=scalar_ms,
                          batch_ms=batch_ms, speedup=scalar_ms / batch_ms,
                          max_abs_iv_pp=float(np.nanmax(np.abs(old - new))) * 100)))
