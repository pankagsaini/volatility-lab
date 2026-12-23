"""Local only. Replay synthetic five-index days against the same monitor and issue writer."""

import collections, contextlib, json, pathlib, os, runpy, time, sys

base = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(base))
from scripts import check_capture_health as health
from scripts.capture_health_issue import reconcile

fixture = runpy.run_path(str(base / "tests/unit/test_capture_health.py"))
make, at, regular = map(fixture.__getitem__, ("documents", "at", "regular"))
data = collections.Counter()
missed = collections.Counter()
false = collections.Counter()
errors = collections.Counter()
start = time.monotonic()


def market(now):
    live, due = health.targets(now, regular)
    d = make(now, due["NFO"])
    # Give each synthetic side its own book, independent of the shared fixture template.
    for key in ("primary latest", "secondary latest"):
        for r in d[key]["records"][:-1]:
            for side in ("call_options", "put_options"):
                leg = r["data"][0][side]
                leg["market_data"] = dict(leg["market_data"])
    for g in health.GROUPS:
        d[g + " status"].update(runtime_used_ms=60000, runtime_limit_minutes=85)
    d["secondary status"].update(cadence_minutes=1, last_archived_symbols=list(health.GROUPS["secondary"]))
    return live, due, d


def check(live, due, d, now, case, alarm):
    data[case] += 1
    try:
        result = health.assess(d, now, live, due)
    except Exception as exc:
        errors[type(exc).__name__] += 1
        return
    if alarm and not result:
        missed[case] += 1
    if not alarm and result:
        false[case] += 1


def mutate(d, g, sym, now, case):
    status = d[g + " status"]
    latest = d[g + " latest"]
    rec = next(r for r in latest["records"] if r["label"].startswith(sym + "|"))
    row = rec["data"][0]
    if case == "fresh":
        return
    if case == "one_leg":
        del row["call_options"]
    if case == "iv_zero":
        row["put_options"]["option_greeks"]["iv"] = 0
    if case == "crossed_pair":
        for side in ("put_options", "call_options"):
            row[side]["market_data"]["bid_price"] = 4
    if case == "stale_spot":
        latest["records"][-1]["data"][sym]["timestamp"] = (now - 3 * health.MINUTE).isoformat()
    if case == "wrong_date":
        latest["day"] = "2026-12-21"
    if case == "future":
        latest["retrieved_at"] = (now + health.MINUTE).isoformat()
    if case == "watchdog":
        status["watchdog_at_ms"] = 0
    if case == "storage":
        status["archive_storage"] = "unknown"
    if case == "triggers":
        if g == "primary":
            status["triggers"] = ["scheduledCapture", "scheduledWatchdog", "scheduledCapture"]
        else:
            status["cadence_minutes"] = 5
    if case == "runtime":
        status["runtime_used_ms"] = 80 * 60000
    if case == "bad_runtime":
        status["runtime_used_ms"] = -1
    if case == "clock_skew":
        status["watchdog_at_ms"] = int((now + 2 * health.MINUTE).timestamp() * 1000)
    if case == "duplicate":
        latest["records"].append(rec)
    if case == "mixed_symbol":
        row["underlying_key"] = "different_symbol"
    if case == "stale_writer":
        status["last_snapshot_at_ms"] = 0
        status["last_archive_writer"] = {"writer": "primary", "at": (now - 15 * health.MINUTE).isoformat()}
    if case == "bad_quantity":
        row["call_options"]["market_data"]["bid_qty"] = row["put_options"]["market_data"]["bid_qty"] = float("nan")


for minute in range(391):
    now = at("2026-12-23", "09:15") + minute * health.MINUTE
    for group, symbols in health.GROUPS.items():
        for symbol in symbols:
            for case in [
                "fresh",
                "one_leg",
                "iv_zero",
                "crossed_pair",
                "stale_spot",
                "wrong_date",
                "future",
                "watchdog",
                "storage",
                "triggers",
                "runtime",
                "bad_runtime",
                "clock_skew",
                "duplicate",
                "mixed_symbol",
                "stale_writer",
                "bad_quantity",
            ]:
                live, due, d = market(now)
                # Exercise each minute after capture, including the opening warm-up.
                live = {ex: now - health.MINUTE for ex in live}
                mutate(d, group, symbol, now, case)
                check(live, due, d, now, case, case != "fresh")
for day, prior in [("2026-12-21", "2026-12-18"), ("2026-12-22", "2026-12-21")]:
    for hour in ["19:42", "20:12", "22:29", "22:30"]:
        now = at(day, hour)
        live, due, d = market(now)
        for g in health.GROUPS:
            d[g + " latest"] = fixture["report"](health.GROUPS[g], at(day, "15:45"))
        for sym, entry in d["eod-chains.json"]["indices"].items():
            entry["day"] = prior
        check(live, due, d, now, "closing_window", hour >= "22:30")
        for sym, entry in d["eod-chains.json"]["indices"].items():
            entry["day"] = "2026-12-14"
        check(live, due, d, now, "older_missing", True)


class Mock:
    def __init__(self):
        self.issues = []
        self.count = collections.Counter()

    def __call__(self, method, route, body=None, **kwargs):
        self.count[method] += 1
        if method == "GET":
            return [[i for i in self.issues if i["state"] == "open"]]
        if method == "POST":
            self.issues.append({"state": "open", "number": len(self.issues) + 1})
        row = self.issues[-1]
        row.update(body)
        if "assignees" in body:
            row["assignees"] = [{"login": a} for a in body["assignees"]]
        return row


api = Mock()
with open(os.devnull, "w") as log, contextlib.redirect_stdout(log):
    for t in range(2000):
        reconcile("example/fixture", ["NIFTY stale"], api=api)
    reconcile("example/fixture", [], api=api, incomplete=True)
    assert api.issues[0]["state"] == "open"
    reconcile("example/fixture", [], api=api)
    assert api.issues[0]["state"] == "closed"
assert api.count["POST"] == 1 and api.count["PATCH"] == 2
print(
    json.dumps(
        dict(
            cases=sum(data.values()),
            repeated_incident=api.count,
            missed=missed,
            false_alarms=false,
            errors=errors,
            elapsed=round(time.monotonic() - start, 2),
        ),
        sort_keys=True,
    )
)
sys.exit(bool(missed or false or errors))
