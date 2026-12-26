"""Use verified private EOD records to fill otherwise missing dated observations."""
from hashlib import sha256
import os
import re

import requests

from scripts import reconcile_snapshots as audit
from scripts.archive_identity import FIELDS, check_source
from scripts.replay_capture_source import existing_archive_token

API = "https://www.googleapis.com/drive/v3/files"


def verified(data, name, label):
    audit.check(name == f"{label}-{sha256(data).hexdigest()}.json.gz")
    return audit.unzip(data)


def read_report(day):
    if day and day < audit.START:
        return None
    root = os.environ["DHAN_STAGING_FOLDER_ID"]
    audit.check(day is None or audit.date.fromisoformat(day).isoformat() == day)
    headers = {"Authorization": "Bearer " + existing_archive_token()}

    def read(path="", **params):
        res = requests.get(API + path, params=params, headers=headers, timeout=(10, 45), allow_redirects=False)
        audit.check(res.status_code == 200)
        return res

    def listing(folder, condition):
        audit.check(re.fullmatch(r"[a-zA-Z0-9_-]+", folder))
        token, entries, seen, ids, names = None, [], set(), set(), set()
        while True:
            result = read(q=f"'{folder}' in parents and trashed = false and {condition}",
                          orderBy="createdTime desc", pageSize=1000, pageToken=token,
                          fields=f"incompleteSearch,nextPageToken,files({FIELDS})").json()
            audit.check(result.get("incompleteSearch") is False)
            for item in result["files"]:
                check_source(root, item, None if folder == root else folder)
                audit.check(item["id"] not in ids and item["name"] not in names)
                ids.add(item["id"])
                names.add(item["name"])
                entries.append(item)
            token = result.get("nextPageToken")
            if not token:
                return entries
            audit.check(token not in seen)
            seen.add(token)

    folders = listing(root, "name = 'upstox-eod-recovery' and mimeType = 'application/vnd.google-apps.folder'")
    if not folders:
        return None if day else ([], None)
    audit.check(len(folders) == 1)
    condition = f"name contains '{day}-'" if day else "mimeType = 'application/gzip'"
    entries = listing(folders[0]["id"], condition)

    approved = {item["id"]: (item["name"], int(item["size"])) for item in entries}

    def load(item, label):
        audit.check(approved.get(item["id"]) == (item["name"], int(item["size"])))
        audit.check(0 < int(item["size"]) <= 40_000_000 and re.fullmatch(r"[a-zA-Z0-9_-]+", item["id"]))
        data = read("/" + item["id"], alt="media").content
        audit.check(len(data) == int(item["size"]))
        return verified(data, item["name"], label)

    if not day:
        return entries, load

    def pack(name, label):
        matches = [e for e in entries if e["name"] == name]
        audit.check(len(matches) == 1)
        return load(matches[0], label)

    for entry in entries:
        if not entry["name"].startswith(day + "-report-"):
            continue
        report = load(entry, day + "-report")
        audit.check(report["schema"] == 1 and report["day"] == day)
        if report["through"] is None and set(report["indices"]) == set(audit.KEYS):
            return report, pack
    return None


def observations(day, symbol, recovery):
    report, load = recovery
    audit.check(report["day"] == day and report["through"] is None and symbol in audit.KEYS)
    name = report["indices"][symbol].get("privatePack")
    if not name:
        return
    obj = load(name, day + "-" + symbol)
    audit.check(obj["day"] == day and obj["schema"] == 2 and obj["symbol"] == symbol and
                obj["source"] == "Upstox via Cloudflare" and obj["timezone"] == "Asia/Kolkata")
    for row in obj["records"]:
        if row["kind"] not in ("iv", "chain"):
            continue
        expiry, t, at = row["expiry"], row["minute"], row["received_ms"]
        audit.check(row["symbol"] == symbol and audit.as_time(at).date().isoformat() == day and
                    audit.minute(audit.as_time(at)) == t and t <= row["requested_ms"] <= at and expiry >= day)
        if row["kind"] == "chain":
            identity, valid = audit.inspect_chain(symbol, expiry, row["chain"], day=day)
            center = next(r for r in row["chain"] if r["strike_price"] == identity[0])
            sides = [center[k]["option_greeks"].get("iv") for k in audit.SIDES]
        else:
            identity, valid = audit.validate(row, symbol, False)
            sides = [row["call_iv"], row["put_iv"]]
        if valid:
            yield expiry, at, identity, sum(sides) / 2


def merge_expiry(day, symbol, window, points, identities, recovery):
    start, end = window["start"], window["end"]
    opened = audit.as_time(start)
    if opened.hour == 9 and opened.minute == 15:
        end = min(end, audit.minute(opened.replace(hour=15, minute=30)))
    additions = {}
    for expiry, at, identity, iv in observations(day, symbol, recovery):
        if expiry != day or not start <= at < end:
            continue
        m = at // audit.MIN
        native = points.get(m)
        if native is not None:
            if native[2] is not None or native[1] != identity[0] or list(identity) != identities.get((symbol, m)):
                continue
        if m not in additions or at > additions[m][0]:
            additions[m] = [at, identity[0], iv]
    points.update(additions)
    print(day, symbol, "verified supplemental ATM pairs", len(additions), flush=True)
    return len(additions)
