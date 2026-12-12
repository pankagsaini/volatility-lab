"""Publish the most recent complete secondary capture for a first visit during a relay outage."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.public_artifact import fetch_json
from scripts.publish_index_research import KEYS, relay
from scripts.snapshot_membership import active_chain_times, session_periods
from volatility_lab.core.market_calendar import IST
from volatility_lab.pricing.pricing_policy import number, timestamp


def validated(report, now):
    fields = ("schema", "provider", "feed", "mode", "status")
    if tuple(report.get(k) for k in fields) != (1, "Upstox", "index-pilot", "snapshot", "complete"):
        raise ValueError("No complete secondary capture")
    day = report["day"]
    stamp = timestamp(report["retrieved_at"])
    catalogue, session = report["catalogue"], report["exchange_session"]
    if (not stamp or stamp > now or stamp.astimezone(IST).date().isoformat() != day
            or session["day"] != day or catalogue["day"] != day or set(catalogue["indices"]) != set(KEYS)):
        raise ValueError("Mismatched session or secondary catalogue")

    def fresh(value):
        when = timestamp(value)
        return when is not None and 0 <= (stamp - when).total_seconds() <= 120

    records = {r["label"]: r for r in report["records"]}
    if len(records) != len(report["records"]) or not fresh(records["quotes"]["retrieved_at"]):
        raise ValueError("Duplicate or stale secondary records")
    quote_receipt = timestamp(records['quotes']['retrieved_at'])
    books = {q["instrument_token"]: q for q in records.pop("quotes")["data"].values()}
    ms = stamp.timestamp() * 1000
    grace = 60000 if report.get("capture_slot") == "close" else 0
    for sym, key in KEYS.items():
        chains = active_chain_times(report, sym, stamp)
        quote = books[key]
        exchange = session["exchanges"]["BFO" if sym == "SENSEX" else "NFO"]
        periods = session_periods(exchange, day, primary=False)
        opened = next((start for start, end in periods
                       if start <= ms < end + (grace if end == exchange["end"] else 60000)), None)
        event = timestamp(quote["timestamp"])
        if (opened is None or not session["start"] <= ms < session["end"] + grace
                or not fresh(quote["timestamp"]) or event > quote_receipt or event.timestamp()*1000 < opened
                or any(t.timestamp()*1000 < opened for t in chains.values())
                or (number(quote["last_price"]) or 0) <= 0):
            raise ValueError(f"Missing eligible {sym} spot")
        meta = catalogue["indices"][sym]
        for expiry in chains:
            spec = meta["contracts"][expiry]
            records.pop(f"{sym}|{expiry}")
            if (number(spec["lot_size"]) or 0) <= 0 or type(spec["weekly"]) is not bool:
                raise ValueError(f"Invalid {sym} contract")
    if records:
        raise ValueError("Unlisted secondary chain")
    allowed = (*fields, "day", "retrieved_at", "catalogue", "exchange_session", "records", "capture_slot")
    return {k: report[k] for k in allowed if k in report}


def publish(output, checkpoint):
    sources = {"relay": lambda: relay("latest"),
               "prior release": lambda: fetch_json(output.name, 20_000_000)}
    if checkpoint.is_file() and checkpoint.stat().st_size <= 20_000_000:
        sources["checkpoint"] = lambda: json.loads(checkpoint.read_bytes())
    candidates = []
    with ThreadPoolExecutor(max_workers=len(sources)) as pool:
        pending = {name: pool.submit(read) for name, read in sources.items()}
        for name, job in pending.items():
            try:
                candidates.append((validated(job.result(), datetime.now(IST)), name))
            except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError) as exc:
                print(f"Secondary snapshot {name} unavailable ({type(exc).__name__})")
    if not any(source == "relay" for _, source in candidates):
        # A session can end with only some indices updating. The last protected
        # minute also carries the original complete report under its dated key.
        best_prior = max((timestamp(row["retrieved_at"]) for row, _ in candidates), default=None)
        try:
            index = relay("marks")
            marks = index.get("marks") if index.get("feed") == "index-pilot" else None
            if isinstance(marks, dict):
                newer = [(at, key, expected) for key, expected in marks.items()
                         if (at := timestamp(expected)) and at <= datetime.now(IST)
                         and (best_prior is None or at > best_prior)]
                for _, key, expected in sorted(newer, reverse=True)[:3]:
                    try:
                        saved = validated(relay("mark", key=key), datetime.now(IST))
                        if saved["retrieved_at"] == expected and key[:10] == saved["day"]:
                            candidates.append((saved, "dated mark"))
                            break
                    except (ValueError, KeyError, TypeError, AttributeError, OSError, RuntimeError):
                        continue
        except (ValueError, OSError, RuntimeError, AttributeError) as exc:
            print(f"Secondary mark index unavailable ({type(exc).__name__})")
    if not candidates:
        # A brand-new deployment can have neither a checkpoint nor a previous
        # release. Keep the other indices and the live relay available to users.
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text('{"schema":1,"feed":"index-pilot","status":"unavailable"}', encoding="utf-8")
        print("::warning::No verified secondary snapshot available for first visits")
        return
    best, source = max(candidates, key=lambda candidate: timestamp(candidate[0]["retrieved_at"]))
    data = json.dumps(best, separators=(",", ":"), allow_nan=False).encode()
    for target in (output, checkpoint):
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(".tmp")
        temp.write_bytes(data)
        temp.replace(target)
    print("Secondary snapshot from", source, "captured", best["retrieved_at"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "docs/secondary-latest-snapshot.json")
    parser.add_argument("--checkpoint", type=Path, required=True)
    args = parser.parse_args()
    publish(args.output, args.checkpoint)
