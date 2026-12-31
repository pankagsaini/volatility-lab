"""Load only sealed, hash-verified daily marks into the existing chart publishers."""
from datetime import date, datetime
import json
import os
from pathlib import Path
import re

from scripts import reconcile_snapshots as a, recovered_observations as recovered
from scripts.primary_archive import START, enabled


def refresh(folder):
    if not enabled(START):
        return
    folder.mkdir(exist_ok=True, parents=True)
    # Never expose the private reports or filenames to the static site.
    entries, load = recovered.read_report(None)
    inventory = {item["name"]: item for item in entries}
    chosen = {}
    for item in entries:
        found = re.fullmatch(r"(\d{4}-\d\d-\d\d)-report-[0-9a-f]{64}\.json\.gz", item["name"])
        if not found or found[1] < START or found[1] in chosen:
            continue
        day = found[1]
        cached = folder / (item["name"] + ".marks")
        if cached.is_file():
            chosen[day] = cached.name
            continue
        report = load(item, day+"-report")
        if report.get("source") != "cloudflare" or report.get("through") is not None:
            continue
        a.check(report["schema"] == 1 and report["day"] == day and set(report["primaryMarks"]) == set(a.KEYS))
        for s in a.KEYS:
            a.check(report["indices"][s]["verifiedArchive"].startswith(day+"-"+s+"-verified-"))
        try:
            from scripts.expiry_replay import retain
            retain(folder, report, inventory, load)
        except Exception as exc:
            print("::warning::Expiry replay will retry", day, type(exc).__name__)
            # Keep this session available to the current charts but do not
            # mark it as cached until its linked packet can be verified.
            retry = folder / (item["name"] + ".pending")
            retry.write_bytes(a.encode(report["primaryMarks"]))
            chosen[day] = retry.name
            continue
        # Only chart observations belong in the public repository's build cache.
        cached.write_bytes(a.encode(report["primaryMarks"]))
        chosen[day] = cached.name
    temp = folder/"latest.tmp"
    temp.write_bytes(a.encode(chosen))
    temp.replace(folder/"latest.json")
    print("Verified primary history", len(chosen), "sessions through", max(chosen, default="pending"))


def history(through):
    target = os.getenv("VL_PRIMARY_CACHE")
    if not target or not enabled(str(through)):
        return
    root = Path(target)
    if not (root/"latest.json").exists():
        return
    for day, name in sorted(json.loads((root/"latest.json").read_bytes()).items()):
        if day > str(through):
            continue
        a.check(date.fromisoformat(day).isoformat() == day and
                re.fullmatch(day+r"-report-[0-9a-f]{64}\.json\.gz\.(marks|pending)", name))
        marks = json.loads((root/name).read_bytes())
        a.check(set(marks) == set(a.KEYS))
        yield day, marks


def primary(observations, through):
    latest, surfaces, closes, eod, final = observations
    for day, data in history(through):
        for s in a.GROUPS["primary"]:
            mark = data[s]
            if mark.get("latest"):
                latest[:] = [r for r in latest if tuple(r[:2]) != (day, s)]
                latest.append((day, s, mark["latest"]))
            if mark.get("surface"):
                a.check(mark["surface"]["date"] == day)
                surfaces[:] = [(k, r) for k, r in surfaces if (k, r["date"]) != (s, day)]
                surfaces.append((s, mark["surface"]))
            if mark.get("close"):
                def trading_date(row):
                    return datetime.fromisoformat(row["As of"]).astimezone(a.IST).date().isoformat()
                a.check(trading_date(mark["close"]) == day)
                closes[:] = [(k, r) for k, r in closes if (k, trading_date(r)) != (s, day)]
                closes.append((s, mark["close"]))
            if mark.get("eod"):
                a.check(mark["eod"]["date"] == day)
                eod.setdefault(s, {})[day] = mark["eod"]
    return latest, surfaces, closes, eod, final


def secondary(bundle, through):
    marks = bundle.setdefault("marks", {})
    for day, data in history(through):
        for s in a.GROUPS["secondary"]:
            for kind, slot, field in [("surface", "1515", "rows"), ("close", "close", "rows"), ("eod", "close", "eod")]:
                row = data[s].get(kind)
                if not row:
                    continue
                for name, mark in marks.items():
                    if name.startswith(day+"_"+slot):
                        mark.get(field, {}).pop(s, None)
                stamp = row.get("available_at") or row.get("AvailableAt")
                entry = marks.setdefault(day+"_"+slot, dict(stamp=stamp, rows={}, eod={}))
                entry.setdefault(field, {})[s] = row
                entry["stamp"] = max(entry.get("stamp") or "", stamp)


def expiry(group, day, recovery):
    if not recovery or not enabled(day) or recovery[0].get("source") != "cloudflare":
        return None
    report, load = recovery
    a.check(report["day"] == day and report["through"] is None)
    windows, series, basis = {}, {}, {}
    for s in a.GROUPS[group]:
        row = report["indices"][s]
        doc = load(row["primaryPack"], day+"-"+s+"-desk")
        a.check(doc["day"] == day and doc["schema"] == 1 and doc["symbol"] == s
                and doc["archive"] == row["verifiedArchive"])
        if "window" not in doc:
            continue
        w = windows[s] = doc["window"]
        seen = set()
        for t, strike, iv in doc["series"]:
            a.check(w["start"] <= t < w["end"] and a.as_time(t).date().isoformat() == day
                    and t//a.MIN not in seen and a.positive(strike) and (iv is None or a.positive(iv)))
            seen.add(t//a.MIN)
        series[s] = doc["series"]
        basis[s] = doc["basis"]
    return windows, series, basis


if __name__ == "__main__":
    refresh(Path(os.environ["VL_PRIMARY_CACHE"]))
