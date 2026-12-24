"""Bind broker IDs to contracts using the public exchange files, never chain IV.

Run outside the live collectors. The reference contains no quotes, access
tokens, trading accounts or instrument details for unrelated securities.
"""
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
import gzip
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
import re
from urllib.request import Request, urlopen

IST = timezone(timedelta(hours=5, minutes=30))
current = ContextVar("dated_option_directory", default=None)
SYMBOLS = {"NSE_INDEX|Nifty 50": "NIFTY", "NSE_INDEX|Nifty Bank": "BANKNIFTY",
           "BSE_INDEX|SENSEX": "SENSEX", "NSE_INDEX|Nifty Fin Service": "FINNIFTY",
           "NSE_INDEX|NIFTY MID SELECT": "MIDCPNIFTY"}
MARKER = "const contractReference = null;"
MAX_BYTES = 40_000_000


def download(exchange):
    url = f"https://assets.upstox.com/market-quote/instruments/exchange/{exchange}.json.gz"
    with urlopen(Request(url, headers={"User-Agent":"VolatilityLab/1.0"}), timeout=25) as response:
        raw = response.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("Instrument file exceeds bound")
    with gzip.GzipFile(fileobj=BytesIO(raw)) as stream:
        body = stream.read(160_000_001)
    if len(body) > 160_000_000:
        raise ValueError("Expanded instrument file exceeds bound")
    return json.loads(body)


def directory(day, fetch=download):
    ids, reverse = {}, set()
    for ex in ("NSE", "BSE"):
        rows = fetch(ex)
        if not isinstance(rows,list) or not all(isinstance(row,dict) for row in rows):
            raise ValueError("Unexpected instrument response")
        for row in rows:
            symbol = SYMBOLS.get(row.get("underlying_key"))
            side = row.get("instrument_type")
            if not symbol or side not in ("CE", "PE"):
                continue
            expiry = datetime.fromtimestamp(row["expiry"]/1000, IST).date().isoformat()
            if expiry < day:
                continue
            strike, token = row["strike_price"], row["instrument_key"]
            identity = (symbol, expiry, strike, side)
            if (row["segment"] != ex+"_FO" or (symbol == "SENSEX") != (ex == "BSE")
                    or not re.fullmatch(ex + r"_FO\|[0-9]+", token)
                    or type(strike) not in (int, float) or not isfinite(strike) or strike <= 0
                    or token in ids or identity in reverse):
                raise ValueError("Conflicting option instrument")
            ids[token] = list(identity)
            reverse.add(identity)
    if {(s, k) for s, _, _, k in reverse} != {(s, k) for s in SYMBOLS.values() for k in ("CE","PE")}:
        raise ValueError("Incomplete index directory")
    return {"day": day, "ids": ids}


def seal(path, reference):
    source = path.read_text(encoding="utf-8")
    if source.count(MARKER) != 1:
        raise ValueError("Expected one reference slot")
    data = json.dumps(reference, separators=(",", ":"), sort_keys=True, allow_nan=False)
    path.write_text(source.replace(MARKER, "const contractReference = "+data+";"), encoding="utf-8")


def bind_scripts(folder):
    """The browser must fetch the matching code and contract list on each change."""
    page = folder / "index.html"
    html = page.read_text(encoding="utf-8")
    for name in ("expiry-chain", "desk-surface"):
        script = "scripts/" + name + ".js"
        version = sha256((folder/script).read_bytes()).hexdigest()[:16]
        html, count = re.subn(re.escape(script) + r'\?v=[\w-]+(?=")', script+"?v="+version, html)
        if count != 1:
            raise ValueError("Ambiguous browser script reference")
    page.write_text(html, encoding="utf-8")


def verify_leg(reference, day, token, symbol, expiry, strike, side):
    # An exchange can reuse tokens after expiry. Never apply today's
    # catalogue retroactively to an older archive.
    if reference and day == reference["day"]:
        if reference["ids"].get(token) != [symbol, expiry, strike, side]:
            raise ValueError("Contract identity unavailable or conflicting")


if __name__ == "__main__":
    reference = directory(datetime.now(IST).date().isoformat())
    seal(Path("docs/scripts/expiry-chain.js"), reference)
    bind_scripts(Path("docs"))
    print("Published independent option identities", reference["day"], len(reference["ids"]))
