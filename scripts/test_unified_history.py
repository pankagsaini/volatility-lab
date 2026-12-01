"""Exercises the offline surface reader against the production DuckDB schema."""

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

import duckdb

from broker_history_database import init
from broker_history_store import COLUMNS
from volatility_lab.storage.iv_calibration import file_sha256, fingerprint, overlap_report
from volatility_lab.storage.unified_history import IST, capture_surface, daily_surface, fixed_leg_iv, vrp_points


class UnifiedHistoryTest(unittest.TestCase):
    symbol = "NIFTY"
    expiry = "2026-11-24"
    following = "2026-12-01"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.path = self.folder / "archive.duckdb"
        self.review = self.folder / "review.json"
        self.db = duckdb.connect(str(self.path))
        init(self.db)

    def tearDown(self):
        self.db.close()

    def row(self, table, values):
        cols = [col for col, _ in COLUMNS[table]]
        self.db.execute(
            f"INSERT INTO {table} ({','.join(cols)},shard,copies) VALUES ({','.join('?' for _ in cols)},'fixture',1)",
            [values.get(k) for k in cols],
        )

    def capture(self, day, delay=5, second=4):
        at = datetime.fromisoformat(day + "T15:15:00+05:30")
        rows = []
        for i, expiry in enumerate((self.expiry, self.following)):
            chain = []
            for off in range(-5, 6):
                strike = 24000 + off * 50
                item = {
                    "expiry": expiry,
                    "underlying_key": "NSE_INDEX|Nifty 50",
                    "underlying_spot_price": 24018,
                    "strike_price": strike,
                }
                for side, field in (("CE", "call_options"), ("PE", "put_options")):
                    iv = 20 + i + (0.25 if side == "CE" else 0.5) * abs(off)
                    item[field] = dict(instrument_key=f"NSE_FO|{strike}{side}", option_greeks={"iv": iv})
                chain.append(item)
            rows.append(
                dict(
                    label=self.symbol + "|" + expiry,
                    chain_retrieved_at=(at + timedelta(seconds=second)).isoformat(),
                    retrieved_at=(at + timedelta(seconds=delay)).isoformat(),
                    data=chain,
                )
            )
        return {
            "provider": "Upstox",
            "mode": "snapshot",
            "status": "complete",
            "day": day,
            "retrieved_at": (at + timedelta(seconds=delay)).isoformat(),
            "catalogue": {
                "day": day,
                "indices": {
                    self.symbol: {
                        "option_expiries": [self.expiry, self.following],
                        "futures": [dict(instrument_key="NSE_FO|f", expiry=self.following)],
                    }
                },
            },
            "records": rows,
        }

    def seed(self, day, native=True, critical=True):
        obj = self.capture(day)
        minute = int(datetime.fromisoformat(day + "T15:15:00+05:30").timestamp())
        for ordinal, record in enumerate(obj["records"], 1):
            expiry = record["label"].split("|")[1]
            if native:
                self.row(
                    "session_calendar",
                    dict(symbol=self.symbol, session_day=day, ordinal=ordinal, cycle="WEEK", expiry=expiry),
                )
            if critical:
                self.db.execute(
                    "INSERT INTO expiry_links VALUES (?,?,?,?::DATE,?,4,2,?)",
                    [self.symbol, "WEEK", ordinal, day, expiry, "calendar_and_traded_candles"],
                )
            for item in record["data"]:
                strike = item["strike_price"]
                spot = item["underlying_spot_price"]
                for side, field in (("CE", "call_options"), ("PE", "put_options")):
                    leg = item[field]
                    iv = leg["option_greeks"]["iv"]
                    offset = (strike - 24000) // 50
                    key = "ATM" + (f"{offset:+d}" if offset else "")
                    self.row(
                        "rolling",
                        dict(
                            symbol=self.symbol,
                            cycle="WEEK",
                            ordinal=ordinal,
                            strike=strike,
                            side=side,
                            spot=spot,
                            minute=minute,
                            open=1,
                            low=1,
                            high=2,
                            close=2,
                            iv=iv / 100,
                            oi=42,
                            volume=11,
                            selector=f"WEEK_{ordinal}_{key}_{'CALL' if side == 'CE' else 'PUT'}",
                        ),
                    )
                    if native:
                        self.row(
                            "quotes",
                            dict(
                                symbol=self.symbol,
                                strike=strike,
                                side=side,
                                spot=spot,
                                expiry=expiry,
                                instrument=leg["instrument_key"],
                                iv_time_us=(minute + 4) * 1_000_000,
                                captured_us=(minute + 5) * 1_000_000,
                                iv_pct=iv,
                                capture_status="complete",
                            ),
                        )
        return minute

    def approve(self, report):
        self.db.close()
        revision = file_sha256(self.path)
        report.update(calibration_db_sha256=revision, release_db_sha256=[revision])
        doc = {
            "report": report,
            "report_sha256": fingerprint(report),
            "approvals": {
                "NIFTY": {
                    "reviewer": "synthetic QA",
                    "reviewed_at": "2026-11-23T09:00:00+05:30",
                    "max_p95_residual_pp": 0.1,
                    "archive_available_at": "2026-11-21T08:00:00+05:30",
                    "unit_evidence": "synthetic known 0.20 vs 20 percent",
                    "annualization_evidence": "synthetic common basis",
                    "valid_from": "2021-11-27",
                    "valid_through": "2026-11-26",
                }
            },
        }
        self.review.write_text(json.dumps(doc))
        return doc

    def test_approved_aggregate_and_native_release_share_one_daily_reader(self):
        from hashlib import sha256

        self.seed("2026-11-20")
        self.db.close()
        rows = []
        for day in ("2026-11-19", "2026-11-20"):
            minute = int(datetime.fromisoformat(day + "T15:15:00+05:30").timestamp())
            rows.append(dict(symbol=self.symbol, cycle="WEEK", date=day, minute=minute, available_at="2026-12-01T14:00:00+05:30",
                             source="dhan_historical", calibration_id="a" * 64, atm_iv_pct=17))
        seed_file = self.folder / "approved.json"
        seed_file.write_text(json.dumps({"schema":"dhan-calibrated-1515-v1", "rows":{self.symbol:rows, "BANKNIFTY":[]}}))
        observed = daily_surface(self.symbol, db_path=self.path, seed_path=seed_file,
                                 seed_sha256=sha256(seed_file.read_bytes()).hexdigest())
        self.assertEqual([(r["source"], r["atm_iv_pct"]) for r in observed], [("dhan_historical",17), ("upstox_live",20)])

    def test_review_precedence_and_fixed_contract_identity(self):
        self.seed("2026-11-19")
        self.seed("2026-11-20")
        self.seed("2026-11-17", False, False)
        minute = self.seed("2026-11-18", False)
        report = overlap_report(self.db, scale=100)
        stats = report["symbols"]["NIFTY"]
        self.assertEqual((stats["matches"], stats["sessions"], stats["sides"]), (88, 2, 2))
        self.assertAlmostEqual(stats["median_raw_ratio"], 0.01)
        self.assertAlmostEqual(stats["p95_abs_residual_pp"], 0)
        doc = self.approve(report)
        self.db.close()
        self.assertEqual(len(daily_surface(self.symbol, db_path=self.path)), 2)
        kw = dict(db_path=self.path, calibration_path=self.review)
        rows = daily_surface(self.symbol, **kw)
        self.assertEqual([r["source"] for r in rows], ["dhan_historical"] * 2 + ["upstox_live"] * 2)
        for row in rows:
            self.assertEqual(row["atm_iv_pct"], 20)
            self.assertEqual(row["skew_2_pp"], 0.5)
            self.assertEqual(row["term_slope_pp"], 1)
        self.assertIsNone(rows[0]["expiry"])
        self.assertIsNone(rows[0]["expiry_source"])
        self.assertEqual((rows[1]["expiry"], rows[1]["expiry_source"]), (self.expiry, "calendar_and_traded_candles"))
        self.assertEqual(rows[0]["available_at"], doc["approvals"]["NIFTY"]["reviewed_at"])
        self.assertEqual(rows[-1]["expiry"], self.expiry)
        self.assertEqual(rows[-1]["call_2_iv_pct"], 20.5)
        req = (self.symbol, self.expiry, 24000, "PE", minute)
        self.assertIsNone(fixed_leg_iv(*req, as_of="2026-11-19T09:00:00+05:30", **kw))
        later = "2026-11-24T10:00:00+05:30"
        fixed = fixed_leg_iv(*req, as_of=later, **kw)
        self.assertEqual(fixed["source"], "dhan_historical")
        self.assertEqual(fixed["iv_pct"], 20)
        self.assertIsNone(fixed_leg_iv(self.symbol, "2026-12-31", 24000, "PE", minute, as_of=later, **kw))
        self.assertIsNone(fixed_leg_iv(self.symbol, self.expiry, 24000, "PE", minute - 86400, as_of=later, **kw))
        self.assertEqual(daily_surface(self.symbol, db_path=self.folder / "absent"), [])
        self.assertFalse((self.folder / "absent").exists())
        # Revised input must not reuse the old review or its availability, even
        # when the archive filename and contract identity remain the same.
        with duckdb.connect(str(self.path)) as changed:
            changed.execute("UPDATE rolling SET iv=100*iv WHERE minute=?", [minute])
        self.assertIsNone(fixed_leg_iv(*req, as_of=later, **kw))
        self.assertEqual([r["source"] for r in daily_surface(self.symbol, **kw)], ["upstox_live"] * 2)
        doc["report"]["scale"] = 1
        self.review.write_text(json.dumps(doc))
        with self.assertRaisesRegex(ValueError, "changed"):
            daily_surface(self.symbol, **kw)

    def test_capture_holes_ambiguity_and_availability(self):
        cap = self.capture("2026-11-20")
        row = capture_surface(cap, self.symbol)
        self.assertEqual(row["available_at"], "2026-11-20T15:15:05+05:30")
        self.assertEqual((row["atm_iv_pct"], row["butterfly_2_pp"]), (20, 0.75))
        self.assertIsNone(vrp_points(row, 16, rv_available_at="2026-11-20T16:00:00+05:30"))
        self.assertIsNone(vrp_points(row, 16, rv_available_at="2026-11-20T15:15:06+05:30"))
        self.assertEqual(vrp_points(row, 16, rv_available_at="2026-11-19T16:00:00+05:30"), 4)
        cap["records"][0]["data"][3].pop("put_options")
        self.assertIsNone(capture_surface(cap, self.symbol)["skew_2_pp"])
        self.assertIsNone(capture_surface(self.capture("2026-11-20", 62), self.symbol))
        for item in cap["records"][0]["data"]:
            item["underlying_spot_price"] = 24025
        self.assertIsNone(capture_surface(cap, self.symbol))
        self.assertIsNone(capture_surface(self.capture("2026-11-21"), self.symbol))

    def test_completed_capture_and_explicit_arrival(self):
        cap = self.capture("2026-11-20")
        cap["retrieved_at"] = "2026-11-20T15:16:07+05:30"
        self.assertEqual(capture_surface(cap, self.symbol)["available_at"], cap["retrieved_at"])
        cap["available_at"] = "2026-11-20T15:19:03+05:30"
        self.assertEqual(capture_surface(cap, self.symbol)["available_at"], cap["available_at"])
        cap["available_at"] = "2026-11-20T15:16:06+05:30"
        self.assertIsNone(capture_surface(cap, self.symbol))
        del cap["available_at"]
        cap["retrieved_at"] = "2026-11-20T15:15:01+05:30"
        self.assertIsNone(capture_surface(cap, self.symbol))
        del cap["retrieved_at"]
        self.assertIsNone(capture_surface(cap, self.symbol))

    def test_calibration_filters_mislabeled_geometry_and_ties(self):
        self.seed("2026-11-19")
        minute = self.seed("2026-11-20")
        self.db.execute("UPDATE rolling SET spot=24025 WHERE minute=? AND ordinal=2", [minute])
        self.db.execute(
            """UPDATE rolling SET selector='WEEK_1_ATM+1_CALL'
                            WHERE minute=? AND selector='WEEK_1_ATM_CALL'""",
            [minute],
        )
        self.db.execute(
            """INSERT INTO rolling SELECT * REPLACE ('WEEK_1_ATM-1_PUT' AS selector)
                        FROM rolling WHERE minute=? AND selector='WEEK_1_ATM_PUT'""",
            [minute],
        )
        stats = overlap_report(self.db, scale=100)["symbols"][self.symbol]
        self.assertEqual(stats["matches"], 88)
        self.assertEqual(stats["excluded_selector_pairs"], 24)
        self.assertEqual(stats["selectors"]["WEEK_1_ATM_CALL"]["sessions"], 1)
        self.assertEqual(stats["selectors"]["WEEK_1_ATM_PUT"]["sessions"], 1)

    def test_release_attestation_separate_from_overlap(self):
        from unittest.mock import patch
        from contextlib import redirect_stdout
        from io import StringIO
        import shutil
        from volatility_lab.storage.iv_calibration import main

        self.seed("2026-11-19")
        self.seed("2026-11-20")
        self.seed("2026-11-18", native=False)
        review = self.approve(overlap_report(self.db, scale=100))["approvals"]
        folder = self.folder / "annual"
        folder.mkdir()
        release = folder / "broker_history_2026.duckdb"
        shutil.copyfile(self.path, release)
        with duckdb.connect(str(release)) as db:
            db.execute("CREATE TABLE release_note AS SELECT 1 AS revision")
        args = ["iv_calibration", "--db", str(self.path), "--scale", "100"]
        for flags, approved in (([], False), (["--release-db", str(folder)], True)):
            output = StringIO()
            with patch("sys.argv", args + flags), redirect_stdout(output):
                main()
            doc = json.loads(output.getvalue())
            doc["approvals"] = review
            self.review.write_text(json.dumps(doc))
            self.assertEqual(doc["report"]["calibration_db_sha256"], file_sha256(self.path))
            self.assertEqual(doc["report"]["release_db_sha256"], [file_sha256(release)] if approved else [])
            kw = dict(calibration_path=self.review, start="2026-11-18", end="2026-11-18")
            if approved:
                self.assertEqual(daily_surface(self.symbol, db_path=release, **kw)[0]["atm_iv_pct"], 20)
                self.assertEqual(daily_surface(self.symbol, db_path=self.path, **kw), [])
            else:
                with self.assertRaisesRegex(ValueError, "release checksums"):
                    daily_surface(self.symbol, db_path=self.path, **kw)

    def test_monthly_cycle_far_and_conflicting_identity(self):
        from copy import deepcopy

        cap = self.capture("2026-11-20")
        scope = cap["catalogue"]["indices"][self.symbol]
        for expiry in ("2026-12-29", "2027-01-26"):
            record = deepcopy(cap["records"][-1])
            record["label"] = self.symbol + "|" + expiry
            for item in record["data"]:
                item["expiry"] = expiry
            cap["records"].append(record)
            scope["option_expiries"].append(expiry)
            scope["futures"].append(dict(instrument_key="NSE_FO|" + expiry, expiry=expiry))
        monthly = capture_surface(cap, self.symbol, cycle="MONTH")
        self.assertEqual((monthly["cycle"], monthly["expiry"], monthly["far_iv_pct"]), ("MONTH", self.following, 21))
        with self.assertRaisesRegex(ValueError, "expiry cycle"):
            capture_surface(cap, "BANKNIFTY", cycle="WEEK")
        record = deepcopy(cap["records"][0])
        for item in record["data"]:
            item["call_options"]["instrument_key"] += "_conflict"
        cap["records"].append(record)
        self.assertIsNone(capture_surface(cap, self.symbol))

    def test_empty_and_unresolved_overlap_is_ineligible(self):
        self.seed("2026-11-20", critical=False)
        report = overlap_report(self.db)
        self.assertEqual(report["symbols"]["NIFTY"]["matches"], 0)
        self.assertIsNone(report["symbols"]["NIFTY"]["median_diff_pp"])
        self.approve(report)
        self.db.close()
        with self.assertRaisesRegex(ValueError, "matched evidence"):
            daily_surface(self.symbol, db_path=self.path, calibration_path=self.review)


if __name__ == "__main__":
    unittest.main()
