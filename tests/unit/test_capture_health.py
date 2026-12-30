import json
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from scripts import check_capture_health as health
from scripts.capture_health_issue import main as notify, reconcile
from scripts.snapshot_membership import UNDERLYINGS


def at(day, hour):
    return datetime.fromisoformat(f"{day}T{hour}:00+05:30")


def regular(day):
    window = [(at(day, "09:15"), at(day, "15:45"))] if day.weekday() < 5 else []
    return {"NFO": window, "BFO": window}


def report(symbols, stamp):
    pilot = symbols[0] in health.GROUPS["secondary"]
    spot = {"label": "quotes", "retrieved_at": stamp.isoformat(),
            "data": {s: dict(instrument_token=UNDERLYINGS[s], timestamp=stamp.isoformat(), last_price=100)
                     for s in symbols}}
    md = dict(bid_price=1, ask_price=2, bid_qty=50, ask_qty=50, quote_timestamp=stamp.isoformat(),
              quote_source="Upstox /v2/market-quote/quotes")
    return {"status": "complete", "mode": "snapshot", "provider": "Upstox", "schema": 1,
            **({"feed": "index-pilot"} if pilot else {"nfo_session_validated": True}),
            "catalogue": {"day": str(stamp.date()), "indices": {
                s: {"option_expiries": ["2027-01-25"]} for s in symbols}},
            "day": str(stamp.date()), "retrieved_at": stamp.isoformat(),
            "records": [{"label": f"{s}|2027-01-25", "chain_retrieved_at": stamp.isoformat(),
                         "retrieved_at": stamp.isoformat(),
                         "data": [{"strike_price": 100, "expiry": "2027-01-25", "underlying_spot_price": 100,
                                   "underlying_key": UNDERLYINGS[s],
                                   "call_options": dict(instrument_key="CE", market_data=md, option_greeks={"iv": 16}),
                                   "put_options": dict(instrument_key="PE", market_data=md, option_greeks={"iv": 17})}]} for s in symbols] + [spot]}


def documents(now, published):
    day = str(published.date())
    result = {"primary status": {"mode": "intraday", "interval": "1", "archive_storage": "ok",
                                 "triggers": ["scheduledCapture", "scheduledWatchdog"],
                                 "last_snapshot_at_ms": str(int(now.timestamp() * 1000))},
              "secondary status": {"minute_schedule": "enabled", "watchdog_installed": True, "cadence_minutes": 1,
                                   "archive_folder_ready": True, "primary_archive_configured": True,
                                   "archive_storage": "ok", "last_archive_writer": {"at": now.isoformat(), "writer": "primary"}},
              "live_state.json": {"forecasts": {}}, "index-research.json": {"indices": {}},
              "eod-chains.json": {"indices": {}}}
    for group, symbols in health.GROUPS.items():
        result[group + " status"].update(runtime_limit_minutes=85, runtime_used_ms=60000)
        result[group + " status"]["watchdog_at_ms"] = int(now.timestamp()*1000)
        result[group + " latest"] = report(symbols, now)
        result["latest-snapshot.json" if group == "primary" else "secondary-latest-snapshot.json"] = report(symbols, published)
        for symbol in symbols:
            forecast = {"training_through": day}
            if group == "primary":
                result["live_state.json"]["forecasts"][symbol] = forecast
            else:
                result["index-research.json"]["indices"][symbol] = {"forecast": forecast}
            result["eod-chains.json"]["indices"][symbol] = {
                "day": day, "as_of": published.isoformat(), "contracts": {"expiry": {}}}
    return result


class TestTargets(unittest.TestCase):
    def test_static_delivery_is_independent_of_fallback(self):
        now = at("2026-12-07", "10:01")
        live, due = health.targets(now, regular)
        docs = documents(now, due["NFO"])
        with patch.object(health.subprocess, 'check_output', return_value=b'[["primary","mixed"]]') as probe:
            issues = health.delivery_checks(docs, now, live)
            self.assertEqual(len(issues), 1)
            self.assertIn("primary", issues[0])
            self.assertIn("mixed", issues[0])
            self.assertNotIn('GH_TOKEN', probe.call_args.kwargs['env'])
            self.assertEqual(health.delivery_checks(docs, now, due), [])
            self.assertEqual(probe.call_count, 1)
        with patch.object(health.subprocess, 'check_output', return_value=b'[["primary","unknown detail"]]'):
            with self.assertRaisesRegex(ValueError, "Invalid delivery check"):
                health.delivery_checks(docs, now, live)
        docs["eod-chains.json"]["indices"]["NIFTY"]["as_of"] = "2026-12-04T09:15:00+05:30"
        self.assertIn("eod-chains.json NIFTY has an unverified closing time",
                      health.assess(docs, now, live, due))

    def test_open_warmup_and_publication_grace(self):
        for hour, live, publish in (("08:00", "2026-12-04T15:37", "2026-12-04"),
                                    ("09:19", "2026-12-04T15:37", "2026-12-04"),
                                    ("09:23", "2026-12-07T09:15", "2026-12-04"),
                                    ("16:45", "2026-12-07T15:37", "2026-12-04"),
                                    ("19:30", "2026-12-07T15:37", "2026-12-07")):
            with self.subTest(hour=hour):
                actual, pub = health.targets(at("2026-12-07", hour), regular)
                self.assertEqual(actual["NFO"].isoformat(timespec="minutes")[:16], live)
                self.assertEqual(str(pub["NFO"].date()), publish)

    def test_independent_holidays_and_evening_session(self):
        def calendar(day):
            if day == date(2026, 12, 6):
                return {"NFO": [], "BFO": [(at(day, "18:00"), at(day, "19:00"))]}
            return regular(day)
        live, due = health.targets(at("2026-12-06", "18:30"), calendar)
        self.assertEqual(live["BFO"], at("2026-12-06", "18:22"))
        self.assertEqual(live["NFO"], at("2026-12-04", "15:37"))
        self.assertEqual(due["BFO"], due["NFO"])
        _, due = health.targets(at("2026-12-06", "22:30"), calendar)
        self.assertEqual(due["BFO"], at("2026-12-06", "19:00"))
        self.assertEqual(due["NFO"], at("2026-12-04", "15:45"))

    def test_break_and_late_publication(self):
        def calendar(day):
            if day == date(2026, 12, 7):
                windows = [(at(day, "10:00"), at(day, "11:00")), (at(day, "18:00"), at(day, "21:00"))]
                return {"NFO": windows, "BFO": windows}
            return regular(day)
        live, _ = health.targets(at("2026-12-07", "12:00"), calendar)
        self.assertEqual(live["NFO"], at("2026-12-07", "10:52"))
        self.assertEqual(health.publication_due(at("2026-12-07", "21:00")), at("2026-12-08", "10:30"))

    def test_invalid_calendar_does_not_suppress_alerts(self):
        for body in ({"status": "error"}, {"status": "success", "data": [{"exchange": "NFO", "start_time": 9, "end_time": 15}]}):
            with self.subTest(body=body), patch.object(health, "fetch", return_value=body), self.assertRaises(ValueError):
                health.sessions(date(2026, 12, 8))
        with patch.object(health, "fetch", return_value={"status": "success", "data": []}):
            self.assertEqual(health.sessions(date(2026, 12, 8)), {"BFO": [], "NFO": []})
        with self.assertRaises(ValueError):
            health.targets(at("2026-12-08", "12:00"), lambda day: {"BFO": [], "NFO": []})


class TestData(unittest.TestCase):
    def setUp(self):
        self.now = at("2026-12-08", "12:00")
        self.live, self.due = health.targets(self.now, regular)
        self.docs = documents(self.now, self.due["NFO"])

    def assess(self):
        return health.assess(self.docs, self.now, self.live, self.due)

    def test_same_minute_untraded_finnifty_needs_two_receipts_and_real_books(self):
        record = self.docs["secondary latest"]["records"][1]
        atm = record["data"][0]
        atm["call_options"].update(instrument_key="NSE_FO|1", option_greeks={"iv": 0},
                                   market_data=dict(atm["call_options"]["market_data"], volume=0, ltp=0))
        atm["put_options"]["instrument_key"] = "NSE_FO|2"
        record["data"].append(dict(atm, strike_price=150,
            call_options=dict(atm["call_options"], instrument_key="NSE_FO|3", option_greeks={"iv": 12}),
            put_options=dict(atm["put_options"], instrument_key="NSE_FO|4")))
        # The cash quote has moved. The strike still follows the option chain.
        self.docs["secondary latest"]["records"][-1]["data"]["FINNIFTY"]["last_price"] = 149
        self.assertEqual(self.assess(), [health.FIN_NOTICE])
        confirmed = set()
        with patch.object(health.subprocess, "check_output", return_value=b'[["secondary","untraded"]]') as probe:
            self.assertEqual(health.delivery_checks(self.docs, self.now, self.live, confirmed), [])
            self.assertEqual(confirmed, {health.FIN_NOTICE})
            context = json.loads(probe.call_args.kwargs["input"])
            self.assertFalse(context["backup"]["secondary"])
            self.assertEqual(context["noTrade"]["missing"], [True, False])
            self.assertEqual(context["noTrade"]["strike"], 100)
            # Exercise the full decision that supplies the issue reporter.
            with (patch.object(health, "datetime", wraps=datetime) as clock,
                  patch.object(health, "endpoints", return_value={k: k for k in self.docs}),
                  patch.object(health, "read_document", side_effect=lambda name, url: self.docs[name]),
                  patch.object(health, "targets", return_value=(self.live, self.due))):
                clock.now.return_value = self.now
                self.assertEqual(health.run(), [])
                copy = json.loads(json.dumps(self.docs["secondary latest"]))
                with patch.dict(self.docs, {health.PUBLIC[1]: copy}):
                    self.assertEqual(health.run(), [])
                    clock.now.return_value = self.now + timedelta(seconds=12)
                    copy.update(capture_source="Cloudflare", capture_slot="close",
                                retrieved_at=(self.now + timedelta(seconds=8)).isoformat())
                    front = copy["records"][1]
                    front["retrieved_at"] = (self.now + timedelta(seconds=4)).isoformat()
                    front["chain_retrieved_at"] = (self.now + timedelta(seconds=3)).isoformat()
                    with patch.dict(front, chain_retrieved_at=None):
                        self.assertTrue(any("no usable chain" in msg for msg in health.run()))
                    self.assertEqual(health.run(), [])
                    with patch.dict(front["data"][0]["call_options"]["market_data"], volume=1):
                        self.assertTrue(any("invalid ATM" in msg for msg in health.run()))
                    other_minute = (self.now - timedelta(minutes=1)).isoformat()
                    with patch.dict(front, retrieved_at=other_minute, chain_retrieved_at=other_minute):
                        for row in front["data"]:
                            for side in ("put_options", "call_options"):
                                row[side]["market_data"]["quote_timestamp"] = other_minute
                        self.assertEqual(health.run(), [health.PUBLIC[1] + " FINNIFTY " + health.UNTRADED_IV])
                        for row in front["data"]:
                            for side in ("put_options", "call_options"):
                                row[side]["market_data"]["quote_timestamp"] = self.now.isoformat()
                    other = front["data"][0]["call_options"]
                    with patch.dict(other, instrument_key="NSE_FO|99"):
                        self.assertEqual(health.run(), [health.PUBLIC[1] + " FINNIFTY " + health.UNTRADED_IV])
                    with patch.dict(copy, retrieved_at=(self.now - timedelta(days=2)).isoformat()):
                        self.assertTrue(any(health.PUBLIC[1] in msg for msg in health.run()))
                    with patch.dict(copy["records"][0]["data"][0]["put_options"], option_greeks={"iv": 0}):
                        self.assertTrue(any("SENSEX" in msg for msg in health.run()))
                with patch.dict(self.docs["primary status"], runtime_used_ms=81 * 60000):
                    self.assertEqual(health.run(), ["primary collector has reached the five-minute runtime reserve"])
                with patch.dict(self.docs["secondary status"], watchdog_installed=False):
                    self.assertEqual(health.run(), ["secondary minute capture or recovery trigger is unavailable"])
                probe.return_value = b'[["secondary","IV"]]'
                failure = health.run()
                self.assertIn(health.FIN_NOTICE, failure)
                self.assertTrue(any("Urgent" in msg for msg in failure))
                probe.return_value = b'[["secondary","untraded"],["primary","unknown"]]'
                self.assertIn(health.FIN_NOTICE, health.run())
        # No public static calls overnight. Only the exact dated Cloudflare
        # close can corroborate the Google close until the next session.
        overnight = at("2026-12-09", "06:30")
        live, published = health.targets(overnight, regular)
        close = published["NFO"]
        google = json.loads(json.dumps(self.docs["secondary latest"]).replace(self.now.isoformat(), close.isoformat()))
        google["capture_slot"] = "close"
        sealed = dict(google, capture_source="Cloudflare")
        pair = {"secondary latest": google, health.PUBLIC[1]: sealed}
        self.assertEqual(health.assess(pair, overnight, live, published), [])
        with patch.dict(sealed, capture_source="Google"):
            self.assertIn(health.FIN_NOTICE, health.assess(pair, overnight, live, published))
        with patch.dict(google, status="partial"):
            self.assertIn(health.FIN_NOTICE, health.assess(pair, overnight, live, published))
        with patch.dict(live, NFO=live["NFO"] + timedelta(minutes=1)):
            self.assertIn(health.FIN_NOTICE, health.assess(pair, overnight, live, published))
        with patch.object(health.subprocess, "check_output", return_value=b'[["secondary","IV"]]'):
            confirmed.clear()
            self.assertIn("Urgent", health.delivery_checks(self.docs, self.now, self.live, confirmed)[0])
            self.assertFalse(confirmed)
        for value in [1, None, "0", False]:
            with patch.dict(atm["call_options"]["market_data"], volume=value):
                self.assertIn("invalid ATM", self.assess()[0])
        with patch.dict(atm["call_options"]["market_data"], ltp=50):
            self.assertIn("invalid ATM", self.assess()[0])
        with patch.dict(self.docs["secondary latest"], enrichment_status="failed"):
            self.assertIn("no usable timestamped", self.assess()[0])
        with patch.dict(record["data"][1], underlying_spot_price=150):
            self.assertIn("inconsistent chain", self.assess()[0])
        record["data"].pop()
        self.assertIn("invalid ATM", self.assess()[0])

    def test_healthy_market(self):
        self.assertEqual(self.assess(), [])

    def test_runtime_reserve_and_trigger_drift(self):
        for group in health.GROUPS:
            s = self.docs[group + " status"]
            for used in (None, -1, False, "0", 80 * 60000, 85 * 60000):
                s["runtime_used_ms"] = used
                self.assertTrue(any(group in x and "runtime" in x for x in self.assess()))
            s["runtime_used_ms"] = 80 * 60000 - 1
        self.assertEqual(self.assess(), [])
        self.docs["primary status"]["triggers"].append("scheduledCapture")
        self.docs["secondary status"]["cadence_minutes"] = 5
        self.assertEqual(sum("trigger" in x for x in self.assess()), 2)

    def test_exchange_file_waits_only_for_previous_verified_session(self):
        for day, prior in (("2026-12-21", "2026-12-18"), ("2026-12-22", "2026-12-21"),
                           ("2026-12-28", "2026-12-24")):
            for hour in ("19:42", "22:29", "22:30"):
                now = at(day, hour)
                live, due = health.targets(now, regular)
                docs = documents(now, due["NFO"])
                entries = docs["eod-chains.json"]["indices"]
                for entry in entries.values():
                    entry["day"] = prior
                waiting = []
                alerts = health.assess(docs, now, live, due, awaiting=waiting)
                self.assertEqual(len(waiting), 0 if hour == "22:30" else 5)
                self.assertEqual(len(alerts), 5 if hour == "22:30" else 0)
                entries["NIFTY"]["day"] = "2026-12-04"
                entries["FINNIFTY"]["contracts"] = {}
                docs["live_state.json"]["forecasts"]["BANKNIFTY"]["training_through"] = prior
                docs["primary status"]["watchdog_at_ms"] = None
                alerts = health.assess(docs, now, live, due)
                for label in ("eod-chains.json NIFTY", "FINNIFTY has no contracts", "live_state.json BANKNIFTY",
                              "primary watchdog"):
                    self.assertTrue(any(label in x for x in alerts), label)

    def test_watchdog_receipts_required_even_outside_market_hours(self):
        self.live = {}
        self.docs["primary status"]["watchdog_at_ms"] = None
        self.docs["secondary status"]["watchdog_at_ms"] = (self.now - timedelta(hours=2)).isoformat()
        self.assertEqual(len([a for a in self.assess() if "execution receipt" in a]), 2)
        for group in health.GROUPS:
            self.docs[group + " status"]["watchdog_at_ms"] = str(int(self.now.timestamp()*1000))
        self.assertEqual(self.assess(), [])

    def test_failure_injections(self):
        for group, symbols in health.GROUPS.items():
            for fault, expected in (("no heartbeat", "watchdog"), ("spot", "spot quote"),
                                    ("order", "spot quote"), ("legs", "ATM option leg"),
                                    ("books", "timestamped option books")):
                with self.subTest(group=group, fault=fault):
                    docs = documents(self.now, self.due["NFO"])
                    records = docs[group + " latest"]["records"]
                    if fault == "no heartbeat":
                        del docs[group + " status"]["watchdog_at_ms"]
                    elif fault == "spot":
                        records[-1]["data"][symbols[0]]["timestamp"] = (self.now - 3 * health.MINUTE).isoformat()
                    elif fault == "order":
                        records[-1]["retrieved_at"] = (self.now - health.MINUTE).isoformat()
                    elif fault == "legs":
                        del records[0]["data"][0]["call_options"]
                    else:
                        records[0]["data"][0]["put_options"]["market_data"]["bid_qty"] = 0
                    alerts = health.assess(docs, self.now, self.live, self.due)
                    self.assertTrue(any(expected in line for line in alerts))

    def test_atm_requires_distinct_contracts_and_positive_iv_even_with_other_books(self):
        for group, symbols in health.GROUPS.items():
            for index, symbol in enumerate(symbols):
                for fault in ("empty", "zero", "missing put", "duplicate", "no key", "boolean"):
                    with self.subTest(group=group, symbol=symbol, fault=fault):
                        data = report(symbols, self.now)
                        chain = data["records"][index]["data"]
                        atm = chain[0]
                        chain.append(dict(atm, strike_price=110))
                        if fault in ("empty", "zero"):
                            for side in ("call_options", "put_options"):
                                atm[side] = dict(atm[side], market_data={"ltp": 0, "oi": 0},
                                                 option_greeks={} if fault == "empty" else {"iv": 0})
                        elif fault == "missing put":
                            atm["put_options"]["option_greeks"]["iv"] = None
                        elif fault == "boolean":
                            atm["call_options"]["option_greeks"]["iv"] = True
                        elif fault == "duplicate":
                            atm["put_options"]["instrument_key"] = "CE"
                        else:
                            del atm["call_options"]["instrument_key"]
                        alerts = []
                        health.check_snapshot(group, data, {symbol: self.now}, self.now, alerts, live=True)
                        self.assertEqual(len(alerts), 1)
                        self.assertIn(symbol, alerts[0])
                        self.assertIn("ATM option leg", alerts[0])

    def test_front_atm_grid_requires_a_bracket_without_a_missing_strike(self):
        for group, symbols in health.GROUPS.items():
            for index, symbol in enumerate(symbols):
                for strikes, expected in [([50, 75, 125, 150], "ATM grid"), ([125, 150], "one-sided"),
                                          ([50, 75], "one-sided"), ([50, 75, 100, 125], None)]:
                    with self.subTest(symbol=symbol, strikes=strikes):
                        data = report(symbols, self.now)
                        record = data["records"][index]
                        record["data"] = [dict(record["data"][0], strike_price=k) for k in strikes]
                        alerts = []
                        health.check_snapshot(group, data, {symbol: self.now}, self.now, alerts, live=True)
                        if expected:
                            self.assertEqual(len(alerts), 1)
                            self.assertIn(expected, alerts[0])
                        else:
                            self.assertEqual(alerts, [])

    def test_fresh_envelope_cannot_hide_old_single_chain(self):
        rec = self.docs["primary latest"]["records"][0]
        rec["chain_retrieved_at"] = at("2026-12-08", "11:45").isoformat()
        rec["retrieved_at"] = self.now.isoformat()
        self.assertEqual(len(self.assess()), 1)
        self.assertIn("NIFTY has no usable chain", self.assess()[0])

    def test_trigger_writer_and_storage_separately(self):
        self.docs["primary status"]["triggers"] = ["scheduledCapture"]
        self.docs["primary status"]["last_snapshot_at_ms"] = "0"
        self.docs["secondary status"].update(archive_storage="unknown")
        self.docs["secondary status"]["last_archive_writer"]["writer"] = "secondary_fallback"
        alerts = self.assess()
        self.assertEqual(len(alerts), 4)
        self.assertTrue(any("primary Drive writer" in line for line in alerts))

    def test_later_expiry_cannot_hide_missing_front_or_future_chain(self):
        for key, symbol in [("primary latest", "NIFTY"), ("latest-snapshot.json", "NIFTY"),
                            ("secondary latest", "SENSEX"), ("secondary-latest-snapshot.json", "SENSEX")]:
            with self.subTest(key=key):
                report = self.docs[key]
                listed = report["catalogue"]["indices"][symbol]["option_expiries"]
                listed.insert(0, "2026-12-15")
                self.assertEqual(len(self.assess()), 1)
                self.assertIn(f"{key} {symbol} has no usable chain", self.assess()[0])
                listed.pop(0)
        self.docs["primary latest"]["records"][0]["chain_retrieved_at"] = (self.now + timedelta(seconds=1)).isoformat()
        self.assertEqual(len(self.assess()), 1)

    def test_repository_warning_precedes_pages_source_recommendation(self):
        self.docs["repository"] = {"size": 750_000_000 // 1024}
        self.assertEqual(self.assess(), [])
        self.docs["repository"]["size"] += 1
        self.assertIn("replay storage growth", self.assess()[0])

    def test_independent_published_freshness(self):
        self.docs["latest-snapshot.json"]["records"].pop(1)
        self.docs["live_state.json"]["forecasts"]["NIFTY"]["training_through"] = "2026-12-04"
        self.docs["index-research.json"]["indices"]["SENSEX"]["forecast"]["training_through"] = "2055-01-01"
        self.docs["eod-chains.json"]["indices"]["FINNIFTY"] = {"day": "bad"}
        self.assertEqual(len(self.assess()), 5)
        self.assertTrue(any("latest-snapshot.json BANKNIFTY" in line for line in self.assess()))

    def test_split_exchange_last_and_verified_option_only_records(self):
        self.live["BFO"] = self.due["BFO"] - 8 * health.MINUTE
        latest = self.docs["secondary latest"]
        latest.update(feed="index-pilot", status="partial")
        sensex, finnifty, midcap, quotes = latest["records"]
        midcap["data"][0].pop("underlying_spot_price")
        latest["records"] = [finnifty, quotes]
        latest["option_only"] = {"records": [midcap], "indices": {
            "MIDCPNIFTY": latest["catalogue"]["indices"].pop("MIDCPNIFTY")}}
        self.docs["last SENSEX"] = report(["SENSEX"], self.due["BFO"])
        self.assertEqual(self.assess(), [])
        del self.docs["last SENSEX"]
        self.assertTrue(any("SENSEX has no usable chain" in line for line in self.assess()))

    def test_failed_calendar_and_unreadable_assets_remain_visible(self):
        urls = {"primary status": "p", "eod-chains.json": "e"}
        with patch.object(health, "endpoints", return_value=urls), patch.object(health, "targets", side_effect=ValueError), \
                patch.object(health, "fetch", side_effect=OSError):
            alerts = health.run()
        self.assertEqual(len(alerts), 3)
        self.assertTrue(any("session timings unavailable" in line for line in alerts))


class TestRepositoryRead(unittest.TestCase):
    @patch.dict(health.os.environ, {"GH_TOKEN": "fixture"})
    def test_authenticated_metadata_and_fallback(self):
        with patch.object(health, "fetch", return_value={"fallback":True}) as fetch, \
                patch.object(health.subprocess, "check_output", return_value=b"1234") as gh:
            self.assertEqual(health.read_document("repository", "url"), {"size":1234})
            self.assertEqual(gh.call_args.args[0][2], "repos/pankagsaini/volatility-lab")
            self.assertNotIn("fixture", str(gh.call_args))
            fetch.assert_not_called()
            self.assertEqual(health.read_document("secondary status", "url"), {"fallback":True})
            gh.side_effect = OSError
            self.assertEqual(health.read_document("repository", "url"), {"fallback":True})


def test_closing_file_grace_preserves_the_same_repair_signal(tmp_path):
    from scripts.continuity import needs_publication
    path = tmp_path / "capture-health.json"
    def pending(*, errors, awaiting):
        awaiting.append("NIFTY")
        return []
    args = ["--report-only", "--report", str(path)]
    with patch.object(health, "run", side_effect=pending):
        assert health.main(args) == 0
    assert json.loads(path.read_bytes()) == [] and needs_publication(path)
    with patch.object(health, "run", return_value=[]):
        assert health.main(args) == 0
    assert not needs_publication(path)
    path.write_text('["eod-chains.json NIFTY has no contracts"]')
    assert needs_publication(path)


def test_report_only_keeps_real_issues_and_fails_on_incomplete_checks(tmp_path):
    path = tmp_path / "capture-health.json"
    args = ["--report", str(path)]
    with patch.object(health, "run", return_value=["old capture"]):
        assert health.main(args) == 1
        assert health.main([*args, "--report-only"]) == 0
        assert json.loads(path.read_bytes()) == ["old capture"]
    with patch.object(health, "run", side_effect=RuntimeError):
        assert health.main([*args, "--report-only"]) == 1
        assert "could not complete" in path.read_text()
    with patch.object(health, "endpoints", return_value={}), patch.object(health, "targets", side_effect=ValueError):
        assert health.main([*args, "--report-only"]) == 1
        assert "session timings unavailable" in path.read_text()


def test_incident_survives_incomplete_empty_or_invalid_reports(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("CHECK_OUTCOME", "success")
    path = tmp_path / "continuity.json"
    args = ["--report", str(path), "--continuity"]
    issue = {}

    def api(method, endpoint, body=None, paginate=False):
        if method == "GET":
            return [[issue]] if issue else [[]]
        if method == "POST":
            issue.update(number=2, state="open", assignees=[{"login": "owner"}])
        if "state" in body:
            issue["state"] = body["state"]
        else:
            issue["body"] = body["body"]
        return issue

    path.write_text('["FINNIFTY coverage"]')
    assert notify(args, api=api) == 0
    assert "::warning::" in capsys.readouterr().out and issue["state"] == "open"
    path.write_text("not json")
    assert notify(args, api=api) == 1
    assert "readable report" in issue["body"] and "FINNIFTY" in issue["body"]
    path.write_text("[]")
    monkeypatch.setenv("CHECK_OUTCOME", "failure")
    assert notify(args, api=api) == 1
    assert issue["state"] == "open" and issue["body"].count("FINNIFTY") == 1
    monkeypatch.setenv("CHECK_OUTCOME", "success")
    assert notify(args, api=api) == 0
    assert issue["state"] == "closed"


class TestIssues(unittest.TestCase):
    def test_dedup_update_recover_and_isolated_notification_test(self):
        issues, writes = [], []

        def fake(method, url, body=None, paginate=False):
            if method == "GET":
                self.assertTrue(paginate)
                return [[i for i in issues if i["state"] == "open"]]
            writes.append(method)
            if method == "POST":
                issue = {"number": len(issues) + 1, "state": "open"}
                issues.append(issue)
            else:
                issue = issues[int(url.split("/")[-1]) - 1]
            issue.update(body)
            if "assignees" in body:
                issue["assignees"] = [{"login": login} for login in body["assignees"]]
            return issue

        repo = "owner/lab"
        reconcile(repo, [], api=fake)
        reconcile(repo, ["stale"], api=fake)
        reconcile(repo, ["stale"], api=fake)
        self.assertEqual(writes, ["POST"])
        reconcile(repo, ["stale", "storage"], api=fake)
        self.assertEqual(writes, ["POST", "PATCH"])
        reconcile(repo, ["notification test"], test=True, api=fake)
        self.assertEqual([i["state"] for i in issues], ["open", "closed"])
        reconcile(repo, [], api=fake)
        self.assertEqual(issues[0]["state"], "closed")

    def test_owner_assignment_required(self):
        api = MagicMock(side_effect=[[[]], {"number": 1, "assignees": []}])
        with self.assertRaisesRegex(RuntimeError, "assign"):
            reconcile("owner/repo", ["stale"], api=api)


if __name__ == "__main__":
    unittest.main()


def test_recovery_requires_same_day_evidence(tmp_path, monkeypatch):
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repo")
    monkeypatch.setenv("CHECK_OUTCOME", "success")
    monkeypatch.setenv("RECOVERY_DAY", "2026-12-21")
    path = tmp_path / "alerts.json"
    args = ["--report", str(path), "--recovery"]
    issue = {}

    def api(method, endpoint, body=None, paginate=False):
        if method == "GET":
            return [[issue]] if issue else [[]]
        if method == "POST":
            issue.update(number=2, state="open", assignees=[{"login": "owner"}])
        if "state" in body:
            issue["state"] = body["state"]
        else:
            issue["body"] = body["body"]
        return issue

    path.write_text('["2026-12-21 NIFTY incomplete evidence. Front IV 315/391, complete 305/391. Keep gaps excluded."]')
    assert notify(args, api=api) == 0
    assert issue["state"] == "open"
    monkeypatch.setenv("RECHECKED_GAP_DAY", "2026-12-22")
    assert notify(args, api=api) == 1
    monkeypatch.setenv("RECHECKED_GAP_DAY", "2026-12-21")
    assert notify(args, api=api) == 0 and issue["state"] == "open"
    monkeypatch.delenv("RECHECKED_GAP_DAY")
    path.write_text("[]")
    monkeypatch.setenv("RECOVERY_DAY", "2026-12-22")
    assert notify(args, api=api) == 0
    assert issue["state"] == "open" and "2026-12-21 unresolved" in issue["body"]
    monkeypatch.setenv("RECOVERY_DAY", "2026-12-21")
    assert notify(args, api=api) == 0
    assert issue["state"] == "closed"
