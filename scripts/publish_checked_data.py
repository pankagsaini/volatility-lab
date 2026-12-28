"""Pass bounded public data to a separate writer with no Drive or broker grants."""

import base64
from datetime import date, datetime, timedelta, timezone
import gzip
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys

BRANCH = {"archive": "backtest-session-data", "expiry": "expiry-iv-data"}
GROUPS = {"primary": {"NIFTY", "BANKNIFTY"}, "secondary": {"FINNIFTY", "MIDCPNIFTY", "SENSEX"}}
IST = timezone(timedelta(hours=5, minutes=30))
# GitHub job output limit is 1 MiB in UTF-16. Keep each environment variable below 128 KiB.
CHUNK = 110_000
PARTS = 4
MAX_BYTES = 6_000_000


def check(ok):
    if not ok:
        raise ValueError("Invalid publication data or destination")


def unique(pairs):
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def sha(value):
    return isinstance(value, str) and re.fullmatch(r"[a-f0-9]{64}", value)


def integer(value):
    return type(value) is int and value >= 0


def series_numbers(obj):
    if isinstance(obj, dict):
        check(obj.keys() <= {"start", "end", "windows", "breakStart", "breakEnd", "startMins", "endMins"})
        for value in obj.values():
            series_numbers(value)
    elif isinstance(obj, list):
        for value in obj:
            series_numbers(value)
    else:
        check(obj is None or (type(obj) in (float, int) and math.isfinite(obj))
              or obj in ("parity", "mid", "trade"))


def validate_expiry(data, group, day):
    check(set(data) == {"schema", "day", "windows", "series", "basis", "rates", "settlements"})
    check(data["schema"] == 1 and data["day"] == day)
    for key in ("series", "windows", "basis", "settlements"):
        check(isinstance(data[key], dict) and data[key].keys() <= GROUPS[group])
    for window in data["windows"].values():
        check(isinstance(window, dict) and 0 < window["start"] < window["end"])
        series_numbers(window)
    for name in ("series", "basis"):
        for symbol, rows in data[name].items():
            check(isinstance(rows, list) and len(rows) <= 1440)
            series_numbers(rows)
            if name == "basis":
                for row in rows:
                    check(len(row) in (6, 7) and row[3] in ("mid", "trade", "parity"))
                    check(len(row) == (7 if row[3] == "parity" else 6))
                    check(integer(row[0]) and integer(row[1]) and row[2] > 0)
            if name == "series":
                last = -1
                for stamp, strike, iv in rows:
                    check(integer(stamp) and stamp // 60000 > last and strike > 0 and (iv is None or iv > 0))
                    check(datetime.fromtimestamp(stamp / 1000, IST).date().isoformat() == day)
                    last = stamp // 60000
    check(isinstance(data["rates"], list))
    for row in data["rates"]:
        check(set(row) == {"source", "checked_at", "sha256", "yield_percent", "model_rate"})
        check(sha(row["sha256"]) and row["source"].startswith("https://www.rbi.org.in/"))
        check(datetime.fromisoformat(row["checked_at"]).tzinfo)
        check(all(math.isfinite(row[k]) for k in ("yield_percent", "model_rate")))
    for sym, row in data["settlements"].items():
        check(set(row) == {"symbol", "expiry", "source", "sha256", "price", "field", "observed_at"})
        check(row["field"] == "SttlmPric")
        check(row["symbol"] == sym and row["expiry"] == day and sha(row["sha256"]))
        check(re.fullmatch(r"https://[\w.-]+\.(?:nseindia|bseindia)\.com/[\w./%-]+", row["source"]))
        check(math.isfinite(row["price"]) and row["price"] > 0 and datetime.fromisoformat(row["observed_at"]).tzinfo)


def validate_archive(data, group):
    check(isinstance(data, dict) and data)
    for day, row in data.items():
        check(date.fromisoformat(day).isoformat() == day)
        check(row.keys() <= {"exchangeClosed", "coverage", "coverageVersion", "missing", "files",
                             "pendingDailyClose", "recoveryProof", "digest", "retryOn", "ivReview"})
        check(integer(row["files"]))
        for field in ("missing", "pendingDailyClose"):
            check(isinstance(row.get(field, []), list) and set(row.get(field, [])) <= GROUPS[group])
        if "retryOn" in row:
            check(date.fromisoformat(row["retryOn"]).isoformat() == row["retryOn"])
        if row.get("exchangeClosed") is True:
            check(set(row) <= {"exchangeClosed", "files", "missing", "retryOn"} and row["files"] == 0 and not row["missing"])
            continue
        check(sha(row["digest"]) and integer(row["coverageVersion"]))
        if "ivReview" in row:
            review = row["ivReview"]
            check(day >= "2026-12-28" and set(review) == {"run", "digest"}
                  and review["digest"] == row["digest"] and integer(review["run"]) and review["run"] > 0)
        check(row["coverage"].keys() <= GROUPS[group])
        for item in row["coverage"].values():
            check(item.keys() <= {"pairedExpiry", "nativeMinutes", "nativePoints", "bookMinutes", "atmTradePairs", "atmBookPairs",
                                  "atmTradePairsAt0922", "expectedMinutes", "unresolvedMinutes", "nativeClose",
                                  "bookAtClose", "candleOnlyMinutes", "missingNativeRanges", "missingBookRanges",
                                  "unresolvedRanges"})
            check(0 <= item["nativeMinutes"] <= item["expectedMinutes"] <= 1440)
            for key, value in item.items():
                if key.endswith("Ranges"):
                    check(isinstance(value, list) and all(re.fullmatch(r"\d\d:\d\d(?:[–-]\d\d:\d\d)?", v) for v in value))
                elif key == "pairedExpiry":
                    check(isinstance(value, str) and date.fromisoformat(value).isoformat() == value and value >= day)
                elif key in ("bookAtClose", "nativeClose"):
                    check(type(value) is bool)
                else:
                    check(integer(value) or (value is None and key.startswith("atm")))
        for sym, proof in row.get("recoveryProof", {}).items():
            check(sym in GROUPS[group] and set(proof) == {"grid", "periods"})
            check(proof["grid"] is None or sha(proof["grid"]))
            for begin, end in proof["periods"]:
                check(begin.startswith(day) and end.startswith(day)
                      and datetime.fromisoformat(begin) < datetime.fromisoformat(end))


def validate(kind, day, files):
    check(date.fromisoformat(day).isoformat() == day)
    names = {g + "-imports.json" if kind == "archive" else f"{day}-{g}.json": g for g in GROUPS}
    check(kind in BRANCH and files.keys() <= names.keys() and (kind != "archive" or len(files) == 2))
    for key, raw in files.items():
        data = json.loads(raw, object_pairs_hook=unique)
        if kind == "archive":
            validate_archive(data, names[key])
        else:
            validate_expiry(data, names[key], day)


def encode(kind, day, base, files):
    validate(kind, day, files)
    check(re.fullmatch("[0-9a-f]{40}", base))
    raw = json.dumps([kind, day, base, files], separators=(",", ":"), ensure_ascii=False).encode()
    check(len(raw) <= MAX_BYTES)
    payload = base64.b64encode(gzip.compress(raw, mtime=0)).decode()
    check(len(payload) <= PARTS * CHUNK)
    return digest(raw), [payload[i*CHUNK:(i+1)*CHUNK] for i in range(PARTS)]


def decode(kind, signature, parts):
    check(len(parts) == PARTS and all(len(p) <= CHUNK for p in parts))
    with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode("".join(parts), validate=True))) as stream:
        raw = stream.read(MAX_BYTES + 1)
    check(len(raw) <= MAX_BYTES and digest(raw) == signature)
    intent, day, base, files = json.loads(raw, object_pairs_hook=unique)
    check(intent == kind and re.fullmatch("[0-9a-f]{40}", base))
    validate(kind, day, files)
    return day, base, files


def git(*args, data=None):
    return subprocess.check_output(["git", *args], input=data).decode().strip()


def head(kind):
    ref = "refs/heads/" + BRANCH[kind]
    sha1, found = git("ls-remote", "--exit-code", "--heads", "origin", ref).split()
    check(found == ref and re.fullmatch("[0-9a-f]{40}", sha1))
    return sha1


def pack(kind, folder):
    check(not folder.is_symlink())
    day = os.environ.get("IV_DAY") or datetime.now(IST).date().isoformat()
    if kind == "archive":
        check(git("-C", str(folder), "branch", "--show-current") == BRANCH[kind])
        base = git("-C", str(folder), "rev-parse", "HEAD")
        paths = [folder / (g + "-imports.json") for g in GROUPS]
    else:
        base = head(kind)
        paths = sorted(folder.glob("*.json"))
    check(all(f.is_file() and not f.is_symlink() for f in paths))
    signature, parts = encode(kind, day, base, {p.name: p.read_text(encoding="utf-8") for p in paths})
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        print("digest=" + signature, file=out)
        for i, part in enumerate(parts):
            print(f"part{i}={part}", file=out)


def publish(kind, signature, parts):
    day, base, files = decode(kind, signature, parts)
    check(os.environ["GITHUB_REF"] == "refs/heads/master" and os.environ["GITHUB_REPOSITORY"] == "pankagsaini/volatility-lab")
    check(git("remote", "get-url", "--push", "origin").removesuffix(".git") ==
          "https://github.com/pankagsaini/volatility-lab")
    check(head(kind) == base)
    if not files:
        return
    ref = "refs/heads/" + BRANCH[kind]
    # Never check out or execute data-branch content. Build an index from the trusted base.
    git("fetch", "--no-tags", "--depth=1", "origin", ref)
    check(git("rev-parse", "FETCH_HEAD") == base)
    git("read-tree", base)
    for name, raw in files.items():
        if kind == "archive":
            old = json.loads(git("show", base + ":" + name))
            check(old.keys() <= json.loads(raw).keys())
        obj = git("hash-object", "-w", "--stdin", data=raw.encode())
        git("update-index", "--add", "--cacheinfo", "100644", obj, name)
    tree = git("write-tree")
    if tree == git("rev-parse", base + "^{tree}"):
        print("No changes")
        return
    new = git("-c", "user.name=github-actions[bot]", "-c",
              "user.email=41898282+github-actions[bot]@users.noreply.github.com",
              "commit-tree", tree, "-p", base, "-m", "Update verified " + kind + " data for " + day)
    git("-c", "credential.helper=!gh auth git-credential", "push", "origin", new + ":" + ref)


if __name__ == "__main__":
    if sys.argv[1] == "pack":
        pack(sys.argv[2], Path(sys.argv[3]))
    elif sys.argv[1] == "publish":
        publish(sys.argv[2], os.environ["DIGEST"], [os.environ["PART" + str(i)] for i in range(PARTS)])
    else:
        raise ValueError("Unsupported publication operation")
