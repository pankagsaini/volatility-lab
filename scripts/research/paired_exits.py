"""Compare exit rules on the same fixed-strike Dhan straddle and continuous traded-minute path."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import date
import json
from math import ceil
from pathlib import Path

import numpy as np

from scripts.research.wing_divergence import dhan_rows, positive
from volatility_lab.backtest.broker_charges import charge


def simulate(bars, step):
    by_time = {m: (s, quotes) for m, s, quotes in bars}
    if len(by_time) != len(bars):
        raise ValueError("Duplicate minute")
    spot = by_time.get(600, (None,))[0]
    if not positive(spot):
        return {"status": "missing 10:00 spot"}
    strike = int(spot / step + .5) * step
    def pair(minute):
        quotes = by_time.get(minute, (None, []))[1]
        prices = {key: p for key, p, _ in quotes}
        if len(prices) != len(quotes):
            raise ValueError("Duplicate contract in minute")
        values = [prices.get(f"{strike}{side}") for side in ("CE", "PE")]
        return values if all(map(positive, values)) else None
    entry = pair(601)
    if not entry:
        return {"status": "missing 10:01 entry"}
    initial = sum(entry)
    result = {"status": "complete", "strike": strike, "entry": entry}
    pending = {}
    for minute in range(602, 916):
        marks = pair(minute)
        if not marks:
            result["status"] = "incomplete price path"
            result["first_missing"] = minute
            break
        for arm in ("scheduled", "early"):
            if arm in result:
                continue
            if arm in pending or minute == 915:
                result[arm] = {"reason": pending.get(arm, "time"), "minute": minute, "prices": marks}
            elif sum(marks) >= 2 * initial:
                pending[arm] = "stop"
            elif arm == "early" and sum(marks) <= .5 * initial:
                pending[arm] = "half"
        if "scheduled" in result and "early" in result:
            break
    return result


def net(row, arm, lot, ticks):
    sells = [p-.05*ticks for p in row["entry"]]
    buys = [p+.05*ticks for p in row[arm]["prices"]]
    if min(sells) <= 0:
        return None
    exchange = "BSE" if row["symbol"] == "SENSEX" else "NSE"
    fees = sum(sum(charge(row["day"], "OPT", p, lot, side, exchange=exchange).values())
               for side, pair in (("sell", sells), ("buy", buys)) for p in pair)
    return sum(sells)-sum(buys)-fees/lot


def summary(rows, ticks):
    priced = [r for r in rows if r.get(f"early_{ticks}") is not None and r.get(f"scheduled_{ticks}") is not None]
    result = {"n": len(priced)}
    if not priced:
        return result
    arrays = []
    for arm in ("scheduled", "early"):
        values = np.array([r[f"{arm}_{ticks}"] for r in priced])
        arrays.append(values)
        result[arm] = {"mean": values.mean(), "total": values.sum(), "win_rate": (values>0).mean(),
                       "worst_5pct": np.sort(values)[:ceil(.05*len(values))].mean(),
                       "avg_minutes": np.mean([r[arm]["minute"]-601 for r in priced])}
    diff = arrays[1]-arrays[0]
    weeks = defaultdict(list)
    for r, value in zip(priced, diff):
        weeks[date.fromisoformat(r["day"]).isocalendar()[:2]].append(value)
    hit = np.array([r["early"]["reason"] == "half" for r in priced])
    scheduled, early = arrays
    later_loss = hit & (scheduled < 0)
    result.update(mean_difference=diff.mean(), half_hits=int(hit.sum()), scheduled_losses=int((scheduled < 0).sum()),
                  half_hits_before_scheduled_loss=int(later_loss.sum()),
                  rescued_timed_losses=int((later_loss & (early >= 0)).sum()))
    if len(weeks) >= 20:
        draws = np.random.default_rng(18410).integers(len(weeks), size=(2000, len(weeks)))
        totals, counts = np.array([(sum(v), len(v)) for v in weeks.values()]).T
        result["difference_ci"] = np.quantile(totals[draws].sum(1)/counts[draws].sum(1), [.025,.975]).tolist()
    return result


def dated_costs_available(record, symbol, day):
    lot = record.get("lot", "")
    listed = record.get("listing_day", "")
    return bool(lot.isdecimal() and int(lot) > 0 and listed and listed < day <= record.get("expiry", "")
                and (symbol != "SENSEX" or day >= "2024-10-01")
                and record.get("range_check") != "contradicted by daily range")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("packs", "scored_sessions", "output"):
        parser.add_argument(key, type=Path)
    parser.add_argument("--workers", type=int, default=1, help="Local pack reader processes")
    parser.add_argument("--cache", type=Path, help="Private local directory for checksummed study results")
    args = parser.parse_args()
    with args.scored_sessions.open(encoding="utf-8") as stream:
        listings = {}
        for record in csv.DictReader(stream):
            key = (record["symbol"], record["cycle"], record["day"])
            if key in listings:
                raise ValueError(f"Duplicate dated listing for {key}")
            listings[key] = record
    all_rows, report = [], {}
    for cycle in ("WEEK", "MONTH"):
        for row in dhan_rows(args.packs, study=simulate, requested_cycle=cycle,
                             workers=args.workers, cache=args.cache):
            sym, day = row["symbol"], row["day"]
            meta = listings.get((sym,cycle,day), {})
            row.update(cycle=cycle, expiry=meta.get("expiry"), lot=meta.get("lot"))
            row["eligible_costs"] = dated_costs_available(meta, sym, day)
            if row["eligible_costs"]:
                for arm in ("scheduled","early"):
                    if arm in row:
                        for ticks in (1,2,5):
                            row[f"{arm}_{ticks}"] = net(row, arm, int(row["lot"]), ticks)
            all_rows.append(row)
    for sym, cycle in sorted({(r["symbol"],r["cycle"]) for r in all_rows}):
        group = [r for r in all_rows if (r["symbol"],r["cycle"])==(sym,cycle) and "2023-12-01"<=r["day"]<"2026-12-01"]
        report[sym+" "+cycle] = {"sessions":len(group), "coverage":dict(Counter(r["status"] for r in group)),
                                  "complete_by_arm":{a:sum(a in r for r in group) for a in ("scheduled","early")},
                                  "slippage":{t:summary(group,t) for t in (1,2,5)},
                                  "years":{y:summary([r for r in group if f"{y-1}-12-01"<=r["day"]<f"{y}-12-01"],1) for y in (2024,2025,2026)}}
    args.output.mkdir(exist_ok=True, parents=True)
    for name, value in (("early-exit",report),("early-exit-sessions",all_rows)):
        (args.output/(name+".json")).write_text(json.dumps(value,allow_nan=False),encoding="utf-8")


if __name__ == "__main__":
    main()
