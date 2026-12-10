"""Replay one delta-triggered adjustment on identical dated, one-lot recorded straddles."""
import argparse
from collections import Counter
from datetime import datetime, time
from hashlib import sha256
import json
from pathlib import Path
from statistics import mean
from math import ceil, isfinite

from scripts.research.wing_divergence import IST
from volatility_lab.backtest.broker_charges import charge

ARMS = ("hold", "close", "roll", "recenter")


class Missing(ValueError):
    pass


def timestamp(point):
    captured = datetime.fromisoformat(point["at"])
    if captured.utcoffset() is None:
        raise ValueError("Capture timestamp must have an offset")
    return int(captured.timestamp() * 1000)


def trades(p, orders, lot, symbol, day, mode, ticks, earliest_ms):
    """Return signed cash, fees and traded premium, all per underlying unit."""
    stamp = timestamp(p)
    chain = {r[0]:r for r in p["chain"]}
    cash = fees = turnover = 0.
    times = []
    for (strike, side), quantity in orders.items():
        if quantity == 0:
            continue
        idx = int(side == "PE")
        if mode == "L1":
            pair = (p.get("quoteEvidence") or {}).get(f"{strike:g}", [])
            book = pair[idx] if len(pair)>idx else None
            if not book or len(book)!=6:
                raise Missing("missing full quote")
            _, t, bid, ask, bid_size, ask_size = book
            if not all(isinstance(x,(int,float)) and isfinite(x) and x>0 for x in (t,bid,ask,bid_size,ask_size)):
                raise Missing("invalid book")
            if not 0 <= stamp-t <= 60000 or bid >= ask:
                raise Missing("stale, locked or crossed book")
            if t < earliest_ms:
                raise Missing("book predates execution window")
            if (ask_size if quantity>0 else bid_size) < abs(quantity)*lot:
                raise Missing("insufficient displayed quantity")
            times.append(t)
            base = ask if quantity>0 else bid
        else:
            row = chain.get(strike)
            base = row[6 if idx else 1] if row else None
            if not base or not isfinite(base) or base <= 0:
                raise Missing("missing captured trade mark")
        price = base + ticks*.05*(1 if quantity>0 else -1)
        if price <= 0:
            raise Missing("nonpositive stressed price")
        fee = sum(charge(day,"OPT",price,abs(quantity)*lot,"buy" if quantity>0 else "sell",
                         exchange="BSE" if symbol=="SENSEX" else "NSE").values())/lot
        cash -= price*quantity
        fees += fee
        turnover += price*abs(quantity)
    if times and max(times)-min(times)>5000:
        raise Missing("leg books over five seconds apart")
    return cash, fees, turnover


def delta(p, key):
    strike, side = key
    row = next((r for r in p["chain"] if r[0]==strike),None)
    v = row[3 if side=="CE" else 8] if row else None
    if not isinstance(v,(float,int)) or not isfinite(v) or not (0 <= (v if side=="CE" else -v) <= 1):
        raise Missing("missing recorded delta")
    return v


def reposition(p, original, arm):
    if arm=="close":
        return set()
    if arm=="recenter":
        if not p.get("atm"):
            raise Missing("missing new ATM")
        return {(p["atm"],s) for s in ("CE","PE")}
    call, put = sorted(original)
    dc, dp = delta(p,call), delta(p,put)
    keep, moving = (call,put) if dc+dp>0 else (put,call)
    target = delta(p,keep)
    candidates = []
    for r in p["chain"]:
        strike = r[0]
        if (strike-moving[0])*(1 if moving[1]=="PE" else -1) <= 0:
            continue
        try:
            deviation = abs(target+delta(p,(strike,moving[1])))
        except Missing:
            continue
        if deviation < abs(dc+dp):
            candidates.append((deviation,abs(strike-moving[0]),strike))
    if not candidates:
        raise Missing("no inward roll reducing delta")
    return {keep,(min(candidates)[2],moving[1])}


def replay(session, mode, ticks):
    day, sym, lot = (session[k] for k in ("date","symbol","lot"))
    # Replay actions at the next actual capture. No bridging a missing action minute.
    def clock(p):
        t=datetime.fromisoformat(p["at"]).astimezone(IST)
        if t.date().isoformat()!=day:
            raise ValueError("Mismatched replay date")
        return t.hour*60+t.minute
    if mode not in ("L1", "marks"):
        raise ValueError("Unknown execution evidence")
    points = sorted(session["points"],key=timestamp)
    by_minute = {}
    for p in points:
        by_minute.setdefault(clock(p),p)
    out = {}
    try:
        if type(lot) is not int or lot <= 0:
            raise Missing("missing dated lot")
        signal, entry = by_minute.get(600),by_minute.get(601)
        if not signal or not entry or not signal.get("atm"):
            raise Missing("missing signal or entry capture")
        original = {(signal["atm"],side) for side in ("CE","PE")}
        entry_cash, entry_fees, entry_turn = trades(entry, {key:-1 for key in original}, lot, sym, day,
                                                   mode, ticks, timestamp(signal)+1)
    except Missing as exc:
        return {"entry_gap":str(exc)}
    trigger = None
    monitor_gap = None
    for minute in range(602,915):
        p = by_minute.get(minute)
        if not p:
            monitor_gap = "missing monitoring minute"
            break
        try:
            net_delta = -sum(delta(p,k) for k in original)
        except Missing as exc:
            monitor_gap=str(exc)
            break
        if abs(net_delta) > .20 + 1e-12:
            trigger = minute
            break
    actionable = trigger is not None and trigger+1 < 915
    out.update(trigger=trigger, actionable=actionable, monitoring_gap=monitor_gap, lot=lot,
               entry_at=entry["at"], strike=signal["atm"])
    reversal = None
    if actionable and 915 in by_minute and trigger+1 in by_minute:
        before = by_minute[trigger]
        after = by_minute[trigger+1]
        finish = by_minute[915]
        if all(isinstance(p.get("spot"), (int, float)) and isfinite(p["spot"]) and p["spot"] > 0
               for p in (entry, before, after, finish)):
            reversal = (before["spot"]-entry["spot"])*(finish["spot"]-after["spot"]) < 0
    out["reversed_move"] = reversal
    scheduled_ms = int(datetime.combine(datetime.fromisoformat(day).date(), time(15,15), IST).timestamp()*1000)
    for arm in ARMS:
        try:
            position=set(original)
            cash, fees, turnover = entry_cash, entry_fees, entry_turn
            new_delta = None
            orders_count=2
            if arm!="hold" and monitor_gap:
                raise Missing(monitor_gap)
            if arm!="hold" and actionable:
                decision=by_minute[trigger]
                fill=by_minute.get(trigger+1)
                if not fill:
                    raise Missing("missing adjustment capture")
                replacement=reposition(decision,original,arm)
                changes={k: int(k in original)-int(k in replacement) for k in original|replacement}
                values=trades(fill,changes,lot,sym,day,mode,ticks,timestamp(decision)+1)
                cash+=values[0]; fees+=values[1]; turnover+=values[2]
                orders_count+=sum(q!=0 for q in changes.values())
                position=replacement
            if actionable and trigger+1 in by_minute:
                try:
                    new_delta=-sum(delta(by_minute[trigger+1],k) for k in position)
                except Missing:
                    pass
            if position:
                if 915 not in by_minute:
                    raise Missing("missing scheduled capture")
                values=trades(by_minute[915],{k:1 for k in position},lot,sym,day,mode,ticks,scheduled_ms)
                cash+=values[0]; fees+=values[1]; turnover+=values[2]; orders_count+=len(position)
            out[arm]=dict(net=cash-fees,fees=fees,turnover=turnover,orders=orders_count,
                          post_delta=new_delta,reversed_move=reversal,net_rupees=(cash-fees)*lot)
        except Missing as exc:
            out[arm]={"gap":str(exc)}
    return out


def summarize(rows):
    result={"sessions":len(rows),"entries":sum("entry_gap" not in r for r in rows),
            "entry_gaps":dict(Counter(r["entry_gap"] for r in rows if "entry_gap" in r))}
    for arm in ARMS:
        valid=[r for r in rows if "net" in r.get(arm,{})]
        paired=[r for r in valid if "net" in r.get("hold",{}) and r.get("actionable")]
        gains=[r[arm]["net"]-r["hold"]["net"] for r in paired]
        reversed_gains=[r[arm]["net"]-r["hold"]["net"] for r in paired if r[arm]["reversed_move"]]
        result[arm]=dict(complete=len(valid),paired_triggered=len(paired),gain=mean(gains) if gains else None,
                         reversal_n=len(reversed_gains),reversal_gain=mean(reversed_gains) if reversed_gains else None,
                         fees=mean(r[arm]["fees"] for r in paired) if paired else None,
                         turnover=mean(r[arm]["turnover"] for r in paired) if paired else None,
                         worst_5pct=mean(sorted(r[arm]["net"] for r in paired)[:ceil(.05*len(paired))]) if paired else None,
                         gaps=dict(Counter(r[arm]["gap"] for r in rows if "gap" in r.get(arm,{}))))
    common = [r for r in rows if r.get("actionable") and all("net" in r.get(a,{}) for a in ARMS)]
    result["four_way_triggered"] = len(common)
    result["common_triggered_sessions"] = [[r["symbol"], r["day"], r["expiry"]] for r in common]
    result["common_cohort"] = {}
    for arm in ARMS:
        totals = [r[arm] for r in common]
        reversals = [r for r in common if r["reversed_move"]]
        changes = [r[arm]["net"]-r["hold"]["net"] for r in common]
        result["common_cohort"][arm] = {
            "n": len(common), "net_points_mean": mean(v["net"] for v in totals) if totals else None,
            "gain_vs_hold": mean(changes) if changes else None,
            "wins_vs_hold": sum(d > 0 for d in changes),
            "fees_mean": mean(v["fees"] for v in totals) if totals else None,
            "turnover_mean": mean(v["turnover"] for v in totals) if totals else None,
            "orders_mean": mean(v["orders"] for v in totals) if totals else None,
            "worst_net_points": min((v["net"] for v in totals), default=None),
            "reversal_n": len(reversals), "reversal_gain_vs_hold": (
                mean(r[arm]["net"]-r["hold"]["net"] for r in reversals) if reversals else None),
        }
    return result


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    args=parser.parse_args()
    root=args.directory
    manifest=json.loads((root/"manifest.json").read_bytes())
    rows=[]
    for item in manifest["sessions"]:
        if item.get("source","").startswith("Dhan"):
            continue
        data=(root/"replay"/item["file"]).read_bytes()
        if sha256(data).hexdigest()!=item["sha256"]:
            raise ValueError("Replay hash mismatch")
        session=json.loads(data)
        chains=[session,*session.get("otherExpiries",{}).values()]
        front=min((c for c in chains if c["expiry"]>=item["date"]),key=lambda c:c["expiry"])
        if (front["symbol"],front["date"])!=(item["symbol"],item["date"]):
            raise ValueError("Replay identity mismatch")
        for mode in ("L1","marks"):
            for ticks in (1,2,5):
                rows.append(dict(symbol=item["symbol"],day=item["date"],expiry=front["expiry"],mode=mode,ticks=ticks,
                                 **replay(front,mode,ticks)))
    report={}
    for mode in ("L1","marks"):
        report[mode]={}
        for ticks in (1,2,5):
            sample=[r for r in rows if r["mode"]==mode and r["ticks"]==ticks]
            report[mode][ticks]={s:summarize([r for r in sample if r["symbol"]==s]) for s in sorted({r["symbol"] for r in sample})}
            report[mode][ticks]["all"]=summarize(sample)
    (root/"adjustments.json").write_text(json.dumps(report,allow_nan=False))
    (root/"adjustment-sessions.json").write_text(json.dumps(rows,allow_nan=False))


if __name__=="__main__":
    main()
