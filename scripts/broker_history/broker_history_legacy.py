"""Import the broker-attributed part of the historical mixed-provider quote archive."""

from collections import defaultdict
from datetime import date, datetime
from pathlib import Path
import re
import zipfile

from broker_history_store import IST, load_archive_json, START, SYMBOLS, quote_records, revision, stamp_us, valid_number, write_shard


def legacy_records(obj, name, symbol, expiry, stats, kind):
    if obj.get("provider") != "Upstox":
        stats["unattributed_or_other_provider"] += 1
        return
    stats["upstox_documents"] += 1
    chain_at = obj.get("broker_received_at")
    if kind == "quotes" and chain_at and obj.get("broker_option_chain"):
        chain_day = datetime.fromtimestamp(stamp_us(chain_at) / 1e6, IST).date().isoformat()
        if chain_day <= expiry and stamp_us(chain_at) >= START * 1000000:
            raw = {
                "provider": "Upstox",
                "mode": "snapshot",
                "status": "complete",
                "day": chain_day,
                "records": [
                    {"label": symbol + "|" + expiry, "retrieved_at": chain_at, "data": obj["broker_option_chain"]}
                ],
            }
            for row in quote_records(raw, name, stats):
                yield (*row[:-2], "legacy_chain", name)
    quotes = obj.get("quotes") or {}
    for c in obj.get("contracts", []):
        side, key = c.get("instrument_type"), c.get("instrument_key")
        if (
            c.get("provider") != "Upstox"
            or c.get("name") != symbol
            or not isinstance(key, str)
            or not key.startswith("NSE_FO|")
        ):
            continue
        listed = c.get("expiry")
        if not listed or (side in ("CE", "PE") and listed != expiry):
            continue
        q = quotes.get("NFO:" + str(c.get("tradingsymbol"))) or {}
        if q.get("provider") != "Upstox" or q.get("instrument_token") != key or not q.get("retrieved_at"):
            continue
        captured = stamp_us(q["retrieved_at"])
        if captured < START * 1000000 or datetime.fromtimestamp(captured / 1e6, IST).date() > date.fromisoformat(
            listed
        ):
            continue
        feed = stamp_us(q["timestamp"]) if q.get("timestamp") else None
        depth = q.get("depth") or {}
        buy, sell = (depth.get("buy") or [{}])[0], (depth.get("sell") or [{}])[0]
        bid, ask = valid_number(buy.get("price")), valid_number(sell.get("price"))
        bq, aq = valid_number(buy.get("quantity")), valid_number(sell.get("quantity"))
        if (
            kind == "forwards"
            and side == "FUT"
            and feed
            and feed <= captured
            and feed // 60000000 == captured // 60000000
        ):
            if None not in (bid, ask, bq, aq) and 0 < bid < ask and min(bq, aq) > 0:
                yield symbol, listed, key, feed, captured, bid, ask, name
        if kind == "quotes" and side in ("CE", "PE") and (valid_number(c.get("strike")) or 0) > 0:
            yield (
                symbol,
                listed,
                c["strike"],
                side,
                key,
                None,
                feed if feed is not None else captured,
                captured,
                feed is None,
                None,
                None,
                bid,
                ask,
                bq,
                aq,
                "legacy_depth",
                name,
            )


def build_legacy(path, out):
    with zipfile.ZipFile(path) as z:
        groups = defaultdict(list)
        for info in z.infolist():
            match = re.fullmatch(r"(NIFTY|BANKNIFTY)/(\d{4}-\d{2}-\d{2})/[0-9a-f]{64}\.json", info.filename)
            if not match:
                raise ValueError("unexpected legacy archive member: " + info.filename)
            groups[match.groups()].append(info)
        for (symbol, expiry), members in sorted(groups.items()):
            signature = revision(["legacy-books-v1", [(i.filename, i.CRC, i.file_size) for i in members]])
            for kind in ("quotes", "forwards"):

                def produce(write, stats):
                    for i in members:
                        obj = load_archive_json(z.read(i))
                        rows = list(legacy_records(obj, path.name + "/" + i.filename, symbol, expiry, stats, kind))
                        if rows:
                            write(zip(*rows))

                write_shard(out, kind, "legacy_" + symbol + "_" + expiry, signature, produce)


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--archive", type=Path, required=True)
    p.add_argument("--out", type=Path, required=True)
    args = p.parse_args()
    build_legacy(args.archive, args.out)
