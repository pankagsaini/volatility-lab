"""Private post-close projections. No writes to D1 and no extra broker traffic."""
from contextlib import closing
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3

SCHEMAS = Path(__file__).resolve().parents[1] / "operations" / "iv-backup"
SESSIONS = 245
DATABASE_BYTES = 500_000_000
ACCOUNT_BYTES = 5_000_000_000
BUFFER_DAYS = 6  # Five retained calendar days and the incoming session.


def previous(archive, day):
    """At most one read of a hash-verified private prior report."""
    doc = latest_report(archive, day)
    return dict(doc.get("capacity", {}), day=doc["day"]) if doc else {}


def latest_report(archive, day, *, same_day=False):
    """Read one immutable report, verifying its bytes and session before use."""
    candidates = []
    for name, item in archive.files.items():
        match = re.fullmatch(r"(\d{4}-\d{2}-\d{2})-report-([0-9a-f]{64})\.json\.gz", name)
        if match and (match[1] == day if same_day else match[1] < day):
            candidates.append((match[1], item.get("modifiedTime", ""), match[2], item))
    if not candidates:
        return {}
    prior, _, digest, item = max(candidates)
    if not 0 < int(item["size"]) < 5_000_000:
        raise ValueError("Invalid prior report size")
    path = archive.path / "previous-capacity"
    archive.mirror._download_file(item["id"], path)
    raw = path.read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("Invalid prior report hash")
    from scripts.reconcile_snapshots import unzip
    doc = unzip(raw)
    if doc["day"] != prior or doc["schema"] != 1 or doc.get("through") is not None:
        raise ValueError("Wrong comparison day")
    return doc


def measure(folder, day, sym):
    """Replay verified local blocks into the production schemas, one index at a time."""
    with closing(sqlite3.connect(":memory:")) as iv, closing(sqlite3.connect(":memory:")) as buf:
        for db, name in ((iv, "schema"), (buf, "buffer")):
            db.executescript((SCHEMAS / (name + ".sql")).read_text())
        columns = {table: [r[1] for r in db.execute("PRAGMA table_info(" + table + ")")]
                   for table, db in (("iv", iv), ("chains", buf), ("books", buf))}
        files = sorted(folder.glob(day + "-" + sym + "-*.vl1"))
        if not files:
            raise ValueError("No verified blocks")
        for path in files:
            raw = path.read_bytes()
            header, body = raw.split(b"\n", 1)
            block = json.loads(header)
            if (block["day"] != day or block["symbol"] != sym or
                    sha256(raw).hexdigest() != path.stem.split("-")[-1]):
                raise ValueError("Unexpected capacity sample")
            metadata = {"name": path.name, "size": len(raw), "hash": sha256(raw).hexdigest(),
                        "stats": block["stats"]}
            iv.execute("INSERT INTO daily VALUES (?,?)",
                       ("d1-export/v1/" + day + "/" + str(block["times"][0]), json.dumps(metadata)))
            for row in block["iv"]:
                if not isinstance(row["strikes"], str):
                    row["strikes"] = json.dumps(row["strikes"], separators=(",", ":"))
                iv.execute("INSERT INTO iv VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", [row[k] for k in columns["iv"]])
            for row in block["entries"]:
                table = {"chain": "chains", "book": "books"}[row["kind"]]
                row["payload"] = body[row["offset"]:row["offset"] + row["size"]]
                fields = columns[table]
                buf.execute("INSERT INTO " + table + " VALUES (" + ",".join("?" * len(fields)) + ")",
                            [row[k] for k in fields])
        def allocated(db):
            return db.execute("PRAGMA page_count").fetchone()[0] * db.execute("PRAGMA page_size").fetchone()[0]
        return allocated(iv), allocated(buf)


def drive(estimates, quota, daily, prior):
    limit, used = int(quota["limit"]), int(quota["usage"])
    if daily <= 0 or not 0 <= used <= limit:
        raise ValueError("Invalid quota or session")
    # Account delta includes delayed uploads, gap candles, retries and unrelated
    # owners' writes. Never subtract a deletion from an observed production rate.
    delta = max(0, used - prior.get("driveUsageBytes", used))
    peak = max(daily, prior.get("peakSessionBytes", 0))
    shared = max(delta, prior.get("peakAccountGrowthBytes", 0))
    # Stress with twice observed archive volume, or a full calendar year at
    # peak net account growth. The two overlap, so never count both in full.
    required = max(2 * peak * SESSIONS, shared * 365)
    estimates.update(driveSessionBytes=daily, driveYearBytes=daily*SESSIONS,
                     driveSessionsLeft=(limit-used)//daily, driveUsageBytes=used,
                     peakSessionBytes=peak, peakAccountGrowthBytes=shared, driveStressBytes=required)
    warnings = []
    if limit-used < required:
        warnings.append("Drive free space below 245 stressed sessions or annual shared-account growth.")
    if "driveUsageBytes" not in prior:
        warnings.append("Drive shared growth unverified until two dated quota observations are available.")
    return warnings


def project(sym, current, staging, sample, prior):
    if min(current, staging, *sample) <= 0:
        raise ValueError("Empty storage sample")
    # Keep the high water marks, including real allocation changes from
    # indexes, incident rows and fragmentation. Never assume compaction.
    iv, buf = sample
    iv_peak = max(iv, current-prior.get("databaseBytes", current), prior.get("peakIVBytes", 0))
    buf_peak = max(buf, staging-prior.get("bufferBytes", staging), prior.get("peakBufferBytes", 0))
    # A policy margin, not a claim about future compression or listing widths.
    annual = current + math.ceil(iv_peak * SESSIONS * 1.2)
    # If cleanup falls behind, reserve the next stressed session even when
    # the existing allocation is above the usual rolling estimate. Do not
    # count on deletions or free-page reuse before the next capture.
    incoming = math.ceil(buf_peak * 1.2)
    rolling = max(staging + incoming, math.ceil(buf_peak * BUFFER_DAYS * 1.2))
    result = dict(databaseBytes=current, bufferBytes=staging, ivSampleBytes=iv, bufferSampleBytes=buf,
                  peakIVBytes=iv_peak, peakBufferBytes=buf_peak, ivYearBytes=annual, rollingBytes=rolling)
    warnings = []
    for name, required in (("annual IV", annual), ("rolling chain and book", rolling)):
        if required >= DATABASE_BYTES:
            warnings.append(f"{sym} D1 {name} stress projection reaches the free database limit.")
    return result, warnings


def compare_day(day, prior):
    return "day" in prior and 0 < (date.fromisoformat(day)-date.fromisoformat(prior["day"])).days <= 7
