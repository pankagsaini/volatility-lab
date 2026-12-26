"""One pinned identity policy for reading and writing existing backup folders."""
from datetime import date
import hashlib
import json
import re

# Digests bind the staging parent, exact folder name and ID, and the two
# verified users' permission IDs and roles. No email addresses or grant data.
PINS = {
    "publication-checkpoints-v1": "aeaebf7e0882534c968761ccbf47152f9ee8358d3d801da59f026ce245d26a6a",
    "upstox-eod-recovery": "b4bc6041947fb97236078e341af94368a9e9b8ef625240449b8f791371f55951",
    "upstox-gap-candles": "7538ff0a7cf0c0df417e194837a760169ac403ab04689ed6deba1eda05717d9c"
}
SYMBOL = r"(?:NIFTY|BANKNIFTY|SENSEX|FINNIFTY|MIDCPNIFTY)"
DAY = r"(\d{4}-\d{2}-\d{2})"
NAMES = {
    "upstox-gap-candles": rf"{SYMBOL}-{DAY}\.json\.gz",
    "publication-checkpoints-v1": r"publication-[0-6]\.json\.gz",
    "upstox-eod-recovery": rf"{DAY}-(?:report|{SYMBOL}(?:-verified|-desk)?)-[0-9a-f]{{64}}\.json\.gz",
}


def allowed_type(folder, name):
    if folder == "upstox-gap-candles" and name == "settled.json":
        return "application/json"
    match = re.fullmatch(NAMES[folder], name)
    if not match or (match.groups() and date.fromisoformat(match[1]).isoformat() != match[1]):
        raise ValueError("Unknown backup file")
    return "application/gzip"


def permission_pin(stage, name, folder, item, parent, *, writing=True):
    permissions = item["permissions"]
    if (item["parents"] != [parent] or item["trashed"] is not False
            or (writing and item["capabilities"]["canEdit"] is not True)
            or any(p["type"] != "user" or p.get("deleted") for p in permissions)
            or sorted(p["role"] for p in permissions) != ["owner", "writer"]):
        raise ValueError("Unapproved backup permissions or location")
    acl = sorted((p["id"], p["role"]) for p in permissions)
    return hashlib.sha256(json.dumps([stage, name, folder, acl], separators=(",", ":")).encode()).hexdigest()


EOD = "upstox-eod-recovery"
FIELDS = "id,name,size,parents,trashed,mimeType,permissions(id,type,role,deleted)"


def check_source(stage, entry, folder=None):
    """The reader never requires edit rights. The two allowed identities and roles still have to match."""
    key = entry["id"]
    if not isinstance(key, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{10,200}", key):
        raise ValueError("Invalid recovery ID")
    if folder is None:
        if entry["name"] != EOD or entry["mimeType"] != "application/vnd.google-apps.folder":
            raise ValueError("Wrong recovery folder")
    elif entry["mimeType"] != allowed_type(EOD, entry["name"]) or key == folder:
        raise ValueError("Wrong recovery file")
    if permission_pin(stage, EOD, folder or key, entry, folder or stage, writing=False) != PINS[EOD]:
        raise ValueError("Unapproved recovery source")
