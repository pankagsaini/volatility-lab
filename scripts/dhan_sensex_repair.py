"""Reconcile Dhan's duplicate front-week SENSEX rows for the September 2025 joint expiry."""
from collections import defaultdict
from datetime import date, datetime, timedelta
import json

import dhan_options_downloader as dhan


# BSE FO bhavcopies for these dates list 25 September as the first SENSEX expiry.
# https://www.bseindia.com/download/BhavCopy/Derivative/BhavCopy_BSE_FO_0_0_0_20250925_F_0000.CSV
JOINT_EXPIRY_DAYS = ("2025-09-23", "2025-09-24", "2025-09-25")
WINDOW = ("SENSEX", date(2025, 9, 15), date(2025, 10, 15))


def reconcile_day(entry, request, reference, endpoint):
    """Choose only among weekly rows, only when the monthly receipt resolves the tie."""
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
    selected, resolved = [], {}
    for epoch, indices in sorted(groups.items()):
        candidates = {tuple(raw[f][i] for f in dhan.OPTION_FIELDS): i for i in indices}
        if len(candidates) == 1:
            selected.append(indices[0])
        else:
            match = reference.get(epoch)
            if match not in candidates or match[dhan.OPTION_FIELDS.index("strike")] is None:
                raise ValueError(f"No corroborated SENSEX candle at {epoch}")
            index = candidates[match]
            selected.append(index)
            resolved[str(epoch)] = index
    if not resolved:
        raise ValueError("Expected conflicting weekly rows")
    response = {"data": {side: {f: [raw[f][i] for i in selected] for f in fields}}}
    dhan.measure(response, endpoint, request)
    return dict(request=request, response=response, retrieved_utc=entry["retrieved_utc"],
                original_response=entry["response"], resolved_source_rows=resolved)


def stage_joint_expiry(partial, scope):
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
                    receipt = reconcile_day(entry, daily, reference, endpoint)
                elif entry["response"] != receipt["original_response"]:
                    raise ValueError(f"SENSEX daily replies disagree between retries: {key} {day}")
                retries.append(dict(file=path.name, sha256=dhan.digest(original), retrieved_utc=entry["retrieved_utc"]))
            receipt["monthly_reference"] = dict(file=monthly, sha256=dhan.digest(blob), expiry="2025-09-25")
            receipt["source_receipts"] = retries
            dhan.save_json(folder / (day + ".json"), receipt)
            total += len(receipt["resolved_source_rows"])
    print("Corroborated conflicting SENSEX series-minutes:", total, flush=True)
