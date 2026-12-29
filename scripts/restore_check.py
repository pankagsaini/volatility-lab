"""One owner-requested in-memory recovery exercise. No credentials or payloads in output."""
from datetime import datetime
from gzip import GzipFile
from hashlib import sha256
from http.client import HTTPSConnection
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlencode

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import archive_identity as identity, drive_preflight as probe

DAY = "2026-12-24"
START = int(datetime.fromisoformat(DAY + "T09:15:00+05:30").timestamp()) * 1000
SYMBOLS = {"NIFTY", "BANKNIFTY", "SENSEX", "FINNIFTY", "MIDCPNIFTY"}
MAX_FILE = 256 * 1024
MAX_JSON = 4 * 1024 * 1024


def require(ok):
    if not ok:
        raise ValueError("Unverified restore")


def reader(env):
    mode = env.get("VL_DRIVE_MODE", "")
    require(not env.get("VL_ARCHIVE_WRITER"))
    if mode == "isolated":
        require(not any(env.get("DHAN_DRIVE_" + k.upper()) for k in probe.FIELDS))
        settings = json.loads(env["VL_ARCHIVE_READER"])
        require(settings["role"] == "reader")
        fields = {k: settings[k].strip() for k in probe.FIELDS}
        fields["scope"] = probe.DRIVE + "readonly"
    else:
        fields, _ = probe.settings(env)
    require(all(fields.values()))
    token = probe.request("oauth2.googleapis.com", "/token", fields={**fields, "grant_type":"refresh_token"})
    require(token.get("token_type") == "Bearer" and isinstance(token["access_token"], str) and token["access_token"])
    if mode == "isolated":
        require(token.get("scope") == fields["scope"])
    return token["access_token"]


def inventory(stage, access):
    require(re.fullmatch(r"[A-Za-z0-9_-]{10,200}", stage))

    def listing(parent, condition):
        params = dict(q=f"'{parent}' in parents and trashed = false and {condition}", pageSize=64,
                      fields=f"incompleteSearch,nextPageToken,files({identity.FIELDS},createdTime)",
                      orderBy="createdTime desc")
        rows = probe.request("www.googleapis.com", "/drive/v3/files?" + urlencode(params), access=access)
        require(rows.get("incompleteSearch") is False and not rows.get("nextPageToken"))
        return rows["files"]

    folder, = listing(stage, f"name = '{identity.EOD}'")
    identity.check_source(stage, folder)
    items, ids = {}, set()
    for row in listing(folder["id"], f"name contains '{DAY}-'"):
        identity.check_source(stage, row, folder["id"])
        name = row["name"]
        require(row["id"] not in ids)
        ids.add(row["id"])
        # Drive can match the day inside another dated name. Validate every
        # returned identity, then admit only the exact leading session date.
        if not name.startswith(DAY+"-"):
            continue
        require(name not in items)
        items[name] = row
    return items


def media(key, access):
    require(re.fullmatch(r"[A-Za-z0-9_-]{10,200}", key))
    conn = HTTPSConnection("www.googleapis.com", timeout=18)
    try:
        conn.request("GET", f"/drive/v3/files/{key}?alt=media", headers={"Authorization":"Bearer "+access})
        response = conn.getresponse()
        require(response.status == 200)
        return response.read(MAX_FILE+1)
    finally:
        conn.close()


def review(items, fetch):
    seen = set()

    def load(name, prefix):
        require(re.fullmatch(re.escape(prefix) + r"-[a-f0-9]{64}\.json\.gz", name))
        row = items[name]
        size = int(row["size"])
        require(0 < size <= MAX_FILE and row["id"] not in seen and len(seen) < 11)
        seen.add(row["id"])
        data = fetch(row["id"])
        require(len(data) == size and name == f"{prefix}-{sha256(data).hexdigest()}.json.gz")
        with GzipFile(fileobj=BytesIO(data)) as gz:
            raw = gz.read(MAX_JSON+1)
        require(0 < len(raw) <= MAX_JSON)
        doc = json.loads(raw)
        require(doc["day"] == DAY and doc["schema"] == 1)
        return doc

    prefix = DAY+"-report"
    name = max((n for n in items if n.startswith(prefix+"-")), key=lambda n:items[n]["createdTime"])
    report = load(name, prefix)
    require(report["source"] == "cloudflare" and report["through"] is None and
            set(report["indices"]) == set(report["primaryMarks"]) == SYMBOLS)
    complete = fallback = 0
    for symbol, row in sorted(report["indices"].items()):
        label = DAY+"-"+symbol
        pack = load(row["verifiedArchive"], label+"-verified")
        desk = load(row["primaryPack"], label+"-desk")
        require(pack["symbol"] == desk["symbol"] == symbol and desk["archive"] == row["verifiedArchive"])
        require(desk["marks"] == report["primaryMarks"][symbol])
        quality = pack["quality"]
        require(quality == {k:v for k,v in row.items() if k not in ("primaryPack","verifiedArchive")})
        require(len(pack["minutes"]) == row["expectedMinutes"] == 391)
        for i, (stamp, choices) in enumerate(pack["minutes"]):
            require(stamp == START + 60000*i and isinstance(choices, dict) and choices)
        require(row["frontAvailable"] == row["completeSnapshotMinutes"] == (389 if symbol == "SENSEX" else 391))
        if symbol == "SENSEX":
            require(row["missingFrontIV"] == ["15:12","15:23"])
        complete += row["completeSnapshotMinutes"]
        fallback += row["googleFallbackChains"]
    require(len(seen) == 11 and complete == 1953 and fallback == 25)
    return len(seen), complete, fallback


def main(env):
    step, loaded = "authorization", 0
    try:
        access = reader(env)
        step = "inventory"
        files = inventory(env["DHAN_STAGING_FOLDER_ID"], access)
        step = "report and links"

        def fetch(key):
            nonlocal loaded
            payload = media(key, access)
            loaded += 1
            return payload

        count, full, backups = review(files, fetch)
    except Exception:
        print(f"Restore verification held at {step} after {loaded} downloads. No files published or changed.")
        return 1
    print("Independent reader scope verified." if env.get("VL_DRIVE_MODE") == "isolated" else
          "Existing grant only. This does not establish restricted access.")
    print(f"{DAY} verified {count} linked files for five indices, {full}/1955 complete minutes, "
          f"{backups} Google fallback chains. Two original gaps preserved.")
    return 0


if __name__ == "__main__":
    sys.exit(main(os.environ))
