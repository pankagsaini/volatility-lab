"""Reconcile Dhan's duplicate front-week SENSEX rows for the September 2025 joint expiry."""
from collections import defaultdict
from datetime import date, datetime, timedelta
import json
import math

import dhan_options_downloader as dhan


# BSE FO bhavcopies for these dates list 25 September as the first SENSEX expiry.
# https://www.bseindia.com/download/BhavCopy/Derivative/BhavCopy_BSE_FO_0_0_0_20250925_F_0000.CSV
JOINT_EXPIRY_DAYS = ("2025-09-23", "2025-09-24", "2025-09-25")
WINDOW = ("SENSEX", date(2025, 9, 15), date(2025, 10, 15))


def resolve_conflict(raw, epoch, candidates, groups, spot_close, offset):
    close = spot_close.get(epoch)
    if close is None or close <= 0:
        raise ValueError(f"Missing SENSEX close at {epoch}")
    # The SENSEX strike interval for this September expiry was 100 index points.
    strike = 100 * (math.floor(close / 100 + 0.5) + offset)
    current = [i for i in candidates.values() if raw["strike"][i] == strike and raw["spot"][i] == close]
    if len(current) == 1:
        return current[0], "spot_and_strike"
    traded = [i for i in current if raw["volume"][i] is not None and raw["volume"][i] > 0]
    if len(traded) == 1 and all(raw["volume"][i] == 0 for i in current if i != traded[0]):
        return traded[0], "spot_strike_and_trade"
    if current and all(raw["volume"][i] == 0 for i in current):
        previous = [i for i in groups.get(epoch - 60, ()) if raw["strike"][i] == strike
                    and raw["spot"][i] == spot_close.get(epoch - 60)]
        last_prices = {raw["close"][i] for i in previous}
        if len(last_prices) == 1:
            price = last_prices.pop()
            carried = [i for i in current if all(raw[f][i] == price for f in ("open", "high", "low", "close"))]
            if len(carried) == 1:
                return carried[0], "same_contract_previous_close"
        if len({tuple(raw[f][i] for f in dhan.OPTION_FIELDS if f != "iv") for i in current}) == 1:
            return current[0], "iv_unresolved"
    raise ValueError(f"No unique SENSEX candle at {epoch}")


def reconcile_day(entry, request, reference, endpoint, spot_close):
    """Choose only among weekly rows, using the independent spot close and contract evidence."""
    if (not dhan.same_request(entry["request"], request) or request["fromDate"] not in JOINT_EXPIRY_DAYS or
            request["toDate"] != str(date.fromisoformat(request["fromDate"]) + timedelta(days=1)) or
            (request["exchangeSegment"], str(request["securityId"]), request["expiryFlag"], str(request["expiryCode"]))
            != ("BSE_FNO", "51", "WEEK", "1")):
        raise ValueError("Unexpected SENSEX repair selector")
    side = "ce" if request["drvOptionType"] == "CALL" else "pe"
    raw = entry["response"]["data"][side]
    fields = ("timestamp", *dhan.OPTION_FIELDS)
    if set(raw) != set(fields) or any(not isinstance(raw[f], list) or
                                      len(raw[f]) != len(raw["timestamp"]) for f in fields):
        raise ValueError("Unexpected SENSEX candle schema")
    groups = defaultdict(list)
    for i, value in enumerate(raw["timestamp"]):
        epoch = dhan.minute_epoch(value, i)
        local = datetime.fromtimestamp(epoch, dhan.IST).date().isoformat()
        if local == request["toDate"]:
            continue  # The broker sometimes includes the exclusive end date.
        if local != request["fromDate"]:
            raise ValueError("SENSEX candle outside daily request")
        groups[epoch].append(i)
    selected, resolved, evidence, withheld = [], {}, {}, set()
    offset = int(request["strike"].removeprefix("ATM") or 0)
    for epoch, indices in sorted(groups.items()):
        candidates = {tuple(raw[f][i] for f in dhan.OPTION_FIELDS): i for i in indices}
        if len(candidates) == 1:
            selected.append(indices[0])
        else:
            match = reference.get(epoch)
            if match not in candidates or match[dhan.OPTION_FIELDS.index("strike")] is None:
                raise ValueError(f"No corroborated SENSEX candle at {epoch}")
            index, rule = resolve_conflict(raw, epoch, candidates, groups, spot_close, offset)
            evidence[str(epoch)] = dict(rule=rule, monthly_source_row=candidates[match])
            if rule == "iv_unresolved":
                withheld.add(len(selected))
            selected.append(index)
            resolved[str(epoch)] = index
    if not resolved:
        raise ValueError("Expected conflicting weekly rows")
    response = {"data": {side: {f: [raw[f][i] for i in selected] for f in fields}}}
    for row in withheld:
        response["data"][side]["iv"][row] = None
    dhan.measure(response, endpoint, request)
    return dict(request=request, response=response, retrieved_utc=entry["retrieved_utc"],
                original_response=entry["response"], resolved_source_rows=resolved, resolution_evidence=evidence)


def stage_joint_expiry(partial, scope):
    scope = list(scope)
    spot_key, spot_endpoint, spot_request = scope[0]
    path = partial / (spot_key + ".json")
    if not path.is_file():
        return
    spot_blob = path.read_bytes()
    spot = json.loads(spot_blob)
    if spot_key != "spot" or spot["endpoint"] != spot_endpoint or not dhan.same_request(spot["request"], spot_request):
        raise ValueError("SENSEX underlying reference selector differs")
    bars, _ = dhan.normalize_candles(spot["response"], spot_endpoint, spot_request)
    dhan.measure_candles(bars, spot_endpoint, spot_request)
    spot_close = dict(zip(bars["timestamp"], bars["close"]))
    spot_hash = dhan.digest(spot_blob)
    total = 0
    for key, endpoint, request in scope:
        if not key.startswith("WEEK_1_") or (partial / (key + ".json")).is_file():
            continue
        folder = partial / (key + ".days")
        if not folder.is_dir():
            continue
        monthly = key.replace("WEEK_", "MONTH_", 1) + ".json"
        ref_path = partial / monthly
        if not ref_path.is_file():
            continue
        blob = ref_path.read_bytes()
        item = json.loads(blob)
        month_req = dict(request, expiryFlag="MONTH")
        if item["endpoint"] != endpoint or not dhan.same_request(item["request"], month_req):
            raise ValueError("Monthly SENSEX reference selector differs")
        candles, _ = dhan.normalize_candles(item["response"], endpoint, month_req)
        dhan.measure_candles(candles, endpoint, month_req)
        reference = {epoch: tuple(candles[f][i] for f in dhan.OPTION_FIELDS)
                     for i, epoch in enumerate(candles["timestamp"])}
        for day in JOINT_EXPIRY_DAYS:
            daily = dict(request, fromDate=day, toDate=str(date.fromisoformat(day) + timedelta(days=1)))
            files = sorted(folder.glob(f"{day}_{day}.*.rejected"))
            if not files:
                continue
            receipt = None
            retries = []
            for path in files:
                original = path.read_bytes()
                entry = json.loads(original)
                if not dhan.same_request(entry["request"], daily):
                    raise ValueError(f"Rejected SENSEX receipt selector differs: {path.name}")
                if receipt is None:
                    receipt = reconcile_day(entry, daily, reference, endpoint, spot_close)
                elif entry["response"] != receipt["original_response"]:
                    raise ValueError(f"SENSEX daily replies disagree between retries: {key} {day}")
                retries.append(dict(file=path.name, sha256=dhan.digest(original), retrieved_utc=entry["retrieved_utc"]))
            receipt["spot_reference_sha256"] = spot_hash
            receipt["monthly_reference"] = dict(file=monthly, sha256=dhan.digest(blob), expiry="2025-09-25")
            receipt["source_receipts"] = retries
            dhan.save_json(folder / (day + ".json"), receipt)
            total += len(receipt["resolved_source_rows"])
    print("Corroborated conflicting SENSEX series-minutes:", total, flush=True)
