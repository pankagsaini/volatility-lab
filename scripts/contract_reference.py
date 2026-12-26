"""Bind broker IDs to contracts using the public exchange files, never chain IV.

Run outside the live collectors. The reference contains no quotes, access
tokens, trading accounts or instrument details for unrelated securities.
"""
import argparse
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
DIRECTORY_START = "2026-12-28"
SEED = Path(__file__).with_name("listing-2026-12-24.json")
SEED_DIGEST = "0242915245062a86e0800852089ee08c90f52195e03ed5f85a2d4f22252ec160"
_grids = ContextVar("option_strikes_by_expiry", default=(None, None))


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


def seed_ids(path=SEED):
    """Only the 23 expiries served at migration, from the verified 24 Dec public directory."""
    raw = path.read_bytes().rstrip(b"\r\n")
    if sha256(raw).hexdigest() != SEED_DIGEST:
        raise ValueError("Unexpected initial option listing")
    ids = {}
    for label, rows in json.loads(raw)["listings"].items():
        symbol, expiry = label.split("|")
        prefix = "BSE_FO|" if symbol == "SENSEX" else "NSE_FO|"
        for strike, call, put in rows:
            for side, token in (("CE", call), ("PE", put)):
                if token is not None:
                    ids[prefix + str(token)] = [symbol, expiry, strike, side]
    return ids


def validate_ids(day, ids):
    """Reject ambiguous or malformed cached contract identities before use."""
    seen = set()
    for token, (symbol, expiry, strike, side) in ids.items():
        prefix = "BSE" if symbol == "SENSEX" else "NSE"
        identity = symbol, expiry, strike, side
        if (not re.fullmatch(prefix + r"_FO\|[0-9]+", token) or symbol not in SYMBOLS.values()
                or not re.fullmatch(r"\d{4}-\d\d-\d\d", expiry) or expiry < day or side not in ("CE", "PE")
                or type(strike) not in (int, float) or not isfinite(strike) or strike <= 0 or identity in seen):
            raise ValueError("Invalid retained option listing")
        seen.add(identity)


def cached_directory(checkpoint, day):
    """An exact session only. The migration seed omits expired contracts."""
    if not checkpoint or not Path(checkpoint).is_file():
        return None
    stored = json.loads(Path(checkpoint).read_bytes())
    ids = stored["ids"] if stored["day"] == day else stored.get("previous", {}).get(day)
    if ids is None or (day == "2026-12-24" and ids == seed_ids()):
        return None
    validate_ids(day, ids)
    if {(s, side) for s, _, _, side in ids.values()} != {(s, side) for s in SYMBOLS.values() for side in ("CE", "PE")}:
        raise ValueError("Incomplete cached index directory")
    return {"day": day, "ids": ids}


def carry(reference, days, checkpoint):
    """Keep the exact previous directories needed by the two snapshots, even over holidays."""
    prior = {}
    if checkpoint and checkpoint.exists():
        old = json.loads(checkpoint.read_bytes())
        prior.update(old.get("previous", {}))
        prior[old["day"]] = old["ids"]
    selected = {}
    for day in set(days):
        if day >= reference["day"]:
            continue
        if day == "2026-12-24":
            prior[day] = seed_ids()
        if day not in prior:
            print("::warning::No independent option listing for retained snapshot", day)
            continue
        ids = prior[day]
        validate_ids(day, ids)
        selected[day] = ids
    result = dict(reference, previous=selected)
    if checkpoint:
        checkpoint.parent.mkdir(parents=True, exist_ok=True)
        # Only the snapshots' own listings go into the browser. The existing
        # Actions checkpoint can also serve a bounded, post-close recovery.
        from volatility_lab.core.market_calendar import session_window
        recent = selected.copy()
        for day in sorted(prior, reverse=True):
            if len(recent) >= 5:
                break
            if day not in recent and DIRECTORY_START <= day < reference["day"] and session_window(day):
                validate_ids(day, prior[day])
                recent[day] = prior[day]
        cached = dict(reference, previous=recent)
        checkpoint.write_text(json.dumps(cached, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    return result


def listed_atm(day, symbol, expiry, spot):
    """Same-day directory only. A missing or one-sided independent grid cannot select ATM."""
    reference = current.get()
    if not reference or day != reference["day"]:
        return None
    source, grids = _grids.get()
    if source is not reference:
        grids = {}
        for s, e, k, _ in reference["ids"].values():
            grids.setdefault((s, e), set()).add(k)
        _grids.set((reference, grids))
    grid = grids.get((symbol, expiry))
    if not grid or not min(grid) <= spot <= max(grid):
        raise ValueError("No independent ATM bracket")
    return min(grid, key=lambda k: (abs(k - spot), k))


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
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkpoint", type=Path)
    args = parser.parse_args()
    reference = directory(datetime.now(IST).date().isoformat())
    days = [json.loads((Path("docs") / name).read_bytes())["day"]
            for name in ("latest-snapshot.json", "secondary-latest-snapshot.json")]
    reference = carry(reference, days, args.checkpoint)
    seal(Path("docs/scripts/expiry-chain.js"), reference)
    bind_scripts(Path("docs"))
    print("Published independent option identities", reference["day"], len(reference["ids"]))
