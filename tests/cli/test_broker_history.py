"""Regression tests for cross-broker identity, missing data and source-time alignment."""

from datetime import datetime
import tempfile
import subprocess
import sys
from pathlib import Path
import unittest

import duckdb
from broker_history_database import init, load, resolve_expiries
from broker_history_store import COLUMNS, write_shard, quote_records, load_archive_json, revision, quote_revision
from collections import Counter
from broker_history_legacy import legacy_records
from broker_history_year import copy_year, publish_years, year_plan
from unittest.mock import Mock, patch
from broker_history_cloud import raw_versions, remote_inputs, bootstrap_years, FROZEN_CANDLES, FROZEN_LEGACY
import json
from broker_history_store import window_order

DAY = "2026-11-24"
EXP = "2026-11-30"
T = int(datetime.fromisoformat(DAY + "T09:15:00+05:30").timestamp())


class BrokerHistoryTests(unittest.TestCase):
    def test_preserve_prior_archive_revision_digests(self):
        self.assertEqual(quote_revision([("NIFTY/2026-12-17.json.gz", "c4eed")]),
                         "013fb3b70c2e289e09059692eab2f15602290ae53490afca1740bbb02c68315f")
        self.assertEqual(revision(["legacy-books-v1", [("\u20b9.json", 4294967295, 17890)]]),
                         "83557c5e5fc52d78fcf167c914a361d475b4706579907590448f20e74066a8d8")
        self.assertEqual(revision([("SENSEX", "2026-12-17", None, True)]),
                         "e082fec70890e00fdd071573d62d3fc16ba288beda1f38d3d133ff6ea3a8edf4")
        meta = {"strike": 25750.0, "side": "CE", "weekly": False}
        self.assertEqual(revision([("NIFTY.json.gz", 512, 7058, 3, meta)]),
                         "ab883b2b27a178df1b5f45daa55e9eedd9fdddc6353539d55b665c8efabbaff6")

    def test_archive_json_refuses_ambiguous_or_invalid_members(self):
        self.assertEqual(load_archive_json(b'{"iv":null}'), {"iv": None})
        self.assertEqual(load_archive_json('{"strike":25750.0}'), {"strike": 25750.0})
        for raw in [b'{"iv":NaN}', b'{"iv":Infinity}', b'{"iv":-Infinity}', b'[1e999]',
                    b'{"a":{"iv":11,"iv":12}}', b'"\xff"', b'{"truncated":']:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                load_archive_json(raw)

    def test_command_entry_points_run_outside_the_checkout(self):
        commands = Path(__file__).resolve().parents[2] / "scripts" / "broker_history"
        with tempfile.TemporaryDirectory() as work:
            for command in sorted(commands.glob("*.py")):
                with self.subTest(command=command.name):
                    result = subprocess.run(
                        [sys.executable, "-E", str(command), "--help"], cwd=work,
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("usage:", result.stdout)

    def setUp(self):
        self.db = duckdb.connect()
        init(self.db)
        self.addCleanup(self.db.close)

    def row(self, table, values):
        self.assertEqual(len(values), len(COLUMNS[table]))
        self.db.execute(
            f"INSERT INTO {table} VALUES ({','.join('?' for _ in range(len(values) + 2))})", [*values, "fixture", 1]
        )

    def opt(self, side, k, t=T, expiry=EXP, close=4):
        self.row("candles", ["NIFTY", expiry, k, side, side + str(k), t, 3, 6, 2, close, 300, 2000, "up-file"])
        self.row(
            "rolling",
            [
                "NIFTY",
                "MONTH",
                1,
                side + str(k),
                side,
                t,
                3,
                6,
                2,
                close,
                300,
                2000,
                k,
                100,
                15 if side == "CE" else 23,
                "d-file",
            ],
        )

    def quote(self, side, k, iv=16, when=T + 5, book=None, capture=None, bid=3, ask=4, expiry=EXP):
        self.row(
            "quotes",
            [
                "NIFTY",
                expiry,
                k,
                side,
                side + str(k),
                when * 10**6,
                (when if book is None else book) * 10**6,
                (when if capture is None else capture) * 10**6,
                book is None,
                100,
                iv,
                bid,
                ask,
                10,
                10,
                "complete",
                "up-live",
            ],
        )

    def test_join_needs_listed_expiry_and_multi_strike_minute_evidence(self):
        for e in ("2026-11-16", EXP, "2026-12-28"):
            self.row("expiries", ["NIFTY", e, False, True])
        for k in (90, 110):
            for side in ("CE", "PE"):
                for t in (T, T + 60, T + 120):
                    self.opt(side, k, t)
        self.quote("CE", 110, book=T + 4)
        resolve_expiries(self.db)
        self.assertEqual(
            self.db.execute("SELECT expiry,matched_minutes,matched_strikes FROM expiry_links").fetchone(), (EXP, 3, 2)
        )
        self.assertEqual(
            self.db.execute(
                "SELECT providers,upstox_bid,dhan_leg_iv_pct FROM combined_option_minutes WHERE side='CE' AND strike=110 AND minute=?",
                [T],
            ).fetchone(),
            ("both", 3, 15),
        )
        self.db.execute("DELETE FROM expiry_links")
        self.assertEqual(
            self.db.execute("SELECT count(*) FROM combined_option_minutes WHERE providers='both'").fetchone()[0], 0
        )
        self.assertGreater(
            self.db.execute(
                "SELECT count(*) FROM combined_option_minutes WHERE expiry IS NULL AND upstox_bid IS NULL"
            ).fetchone()[0],
            0,
        )

    def test_otm_leg_and_atm_method_preserve_observations(self):
        for k in (90, 100, 110):
            self.quote("CE", k, 15)
            self.quote("PE", k, 25)
        self.quote("PE", 120, 30)
        results = self.db.execute(
            "SELECT strike,call_iv_pct,put_iv_pct,strike_iv_pct FROM strike_iv ORDER BY strike"
        ).fetchall()
        self.assertEqual(results, [(90, 15, 25, 25), (100, 15, 25, 20), (110, 15, 25, 15), (120, None, 30, None)])
        self.row("forwards", ["NIFTY", EXP, "future", (T + 1) * 10**6, (T + 2) * 10**6, 111, 113, "future-source"])
        self.assertEqual(
            self.db.execute("SELECT strike_iv_pct,strike_iv_method FROM strike_iv WHERE strike=110").fetchone(),
            (25, "listed_future_otm_put"),
        )
        self.db.execute("UPDATE forwards SET received_us=received_us+6000000")
        self.assertEqual(
            self.db.execute("SELECT strike_iv_method FROM strike_iv WHERE strike=110").fetchone()[0], "spot_otm_call"
        )

    def test_books_require_valid_spread_and_time_and_retain_capture_only(self):
        self.quote("CE", 100, book=T + 1)
        self.quote("CE", 110, book=T - 130)
        self.quote("CE", 120, book=T + 1, capture=T + 65)
        self.quote("CE", 130, book=T + 1, bid=5, ask=4)
        self.quote("CE", 140)
        self.quote("CE", 150, book=T + 1, bid=4, ask=4)
        self.quote("CE", 160, bid=4, ask=4)
        self.assertEqual(self.db.execute("SELECT count(*) FROM upstox_chain_observations WHERE bid=ask").fetchone(), (2,))
        self.assertEqual(self.db.execute("SELECT strike FROM upstox_minute_books").fetchall(), [(100,)])
        self.assertEqual(self.db.execute("SELECT strike FROM upstox_capture_books").fetchall(), [(140,)])

    def test_duplicate_shard_replay_and_replacement_are_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            vals = ["NIFTY", EXP, 100, "CE", "key", T, 3, 6, 2, 4, 300, 2000, "source"]
            for rev, close in [("a", 4), ("b", 5)]:
                vals[9] = close
                write_shard(p, "candles", "source", rev, lambda write, stats: write(zip(vals, vals)))
                load(self.db, p)
                load(self.db, p)
                self.assertEqual(self.db.execute("SELECT close,copies FROM candles").fetchall(), [(close, 2)])
                self.assertEqual(
                    self.db.execute("SELECT source_rows,stored_rows FROM imported_shards").fetchone(), (2, 1)
                )
            self.opt("CE", 100, close=3)
            self.assertEqual(self.db.execute("SELECT variants FROM candle_conflicts").fetchone(), (2,))
            self.assertFalse(self.db.execute("SELECT * FROM upstox_candles").fetchall())

    def test_partition_order_sorts_both_indices_by_window(self):
        paths = [
            "BANKNIFTY_2023-01-21_2023-02-20.zip",
            "NIFTY_2021-11-27_2021-12-27.zip",
            "BANKNIFTY_2021-11-27_2021-12-27.zip",
        ]
        self.assertEqual(sorted(paths, key=window_order), [paths[1], paths[2], paths[0]])

    def test_uncorroborated_token_history_is_only_a_reported_candle(self):
        self.opt("CE", 110)
        self.assertEqual(self.db.execute("SELECT count(*) FROM upstox_reported_candles").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM upstox_candles").fetchone()[0], 0)
        self.db.execute("UPDATE candles SET instrument='NSE_FO|9'")
        self.db.execute(
            "INSERT INTO observed_contract_sessions VALUES (?,?,?,?,?,?,?)",
            ["NIFTY", EXP, 110, "CE", "NSE_FO|9", (T + 19800) // 86400, "capture"],
        )
        self.assertEqual(
            self.db.execute("SELECT identity_basis FROM upstox_candles").fetchone()[0], "captured_contract_session"
        )

    def test_legacy_quote_needs_provider_and_stable_key(self):
        stamp = DAY + "T09:15:02+05:30"
        obj = {
            "provider": "Upstox",
            "contracts": [
                {
                    "provider": "Upstox",
                    "name": "NIFTY",
                    "expiry": EXP,
                    "tradingsymbol": "call",
                    "instrument_type": "CE",
                    "instrument_key": "NSE_FO|1",
                    "strike": 110,
                }
            ],
            "quotes": {
                "NFO:call": {
                    "provider": "Upstox",
                    "instrument_token": "NSE_FO|1",
                    "timestamp": stamp,
                    "retrieved_at": stamp,
                    "depth": {"buy": [{"price": 2, "quantity": 5}], "sell": [{"price": 3, "quantity": 9}]},
                }
            },
        }

        def parsed():
            return list(legacy_records(obj, "archived", "NIFTY", EXP, Counter(), "quotes"))

        row = parsed()[0]
        self.assertEqual(row[11:15], (2, 3, 5, 9))
        self.assertIsNone(row[5])
        self.assertIsNone(row[10])
        obj["quotes"]["NFO:call"]["instrument_token"] = "NSE_FO|2"
        self.assertEqual(parsed(), [])
        obj["provider"] = None
        self.assertEqual(parsed(), [])

    def test_one_canonical_strike_iv_prefers_native_upstox_then_dhan(self):
        self.opt("CE", 110)
        self.opt("PE", 110)
        self.db.execute("INSERT INTO expiry_links VALUES ('NIFTY','MONTH',1,?,?,3,2,'fixture')", [DAY, EXP])
        self.quote("CE", 110, 18)
        self.quote("PE", 110, 20)

        def selected():
            return self.db.execute("SELECT provider,strike_iv_pct FROM historical_strike_iv").fetchall()

        self.assertEqual(selected(), [("Upstox", 18)])
        self.db.execute("UPDATE quotes SET captured_us=? ", [(T + 61) * 1000000])
        self.assertEqual(selected(), [])
        self.assertEqual(self.db.execute("SELECT provider,strike_iv_pct FROM raw_historical_strike_iv").fetchall(),
                         [("Dhan", 15)])
        self.db.execute("DELETE FROM expiry_links")
        self.db.execute("UPDATE quotes SET captured_us=iv_time_us")
        self.assertEqual(selected(), [("Upstox", 18)])

    def test_catalogue_and_changing_oi_can_corroborate_vendor_specific_bars(self):
        self.row("session_calendar", ["NIFTY", DAY, "MONTH", 1, EXP])
        for n in range(8):
            for k in (90, 110):
                for side in ("CE", "PE"):
                    minute = T + n * 60
                    quantity = 1000 + n + (50 if side == "CE" else 0)
                    self.row(
                        "rolling",
                        ["NIFTY", "MONTH", 1, "ATM", side, minute, 3, 5, 2, 4, 300, quantity, k, 100, 15, "dhan"],
                    )
                    self.row("chain_oi", ["NIFTY", EXP, k, side, minute, (minute + 5) * 1000000, quantity])
        resolve_expiries(self.db)
        self.assertEqual(
            self.db.execute(
                "SELECT expiry,evidence_method,matched_minutes,matched_strikes FROM expiry_links"
            ).fetchone(),
            (EXP, "dated_catalogue_and_changing_open_interest", 8, 2),
        )
        # If two expiries have the same trajectories the catalogue alone cannot prove identity.
        self.db.execute("INSERT INTO chain_oi SELECT * REPLACE ('2026-12-28' AS expiry) FROM chain_oi")
        self.db.execute("DELETE FROM link_build")
        resolve_expiries(self.db)
        self.assertEqual(self.db.execute("SELECT count(*) FROM expiry_links").fetchone()[0], 0)

    def test_drive_read_inventory_keeps_distinct_versions_of_same_capture(self):
        name = "2026-11-20_snapshot_153000_complete.json.gz"

        def item(key, digest):
            return {"id": key, "name": name, "size": "16", "md5Checksum": digest * 32, "mimeType": "application/gzip"}

        records = [
            item("c", "b"),
            item("b", "a"),
            item("a", "a"),
            {"name": "not/a/checkpoint", "id": "invalid", "mimeType": "text/plain"},
        ]
        drive = Mock()
        drive.archive_files = {}
        with patch("broker_history_cloud.raw_children", return_value=records):
            found = remote_inputs(drive, "raw")
        chosen = found["quotes", "2026-11-20"]
        self.assertEqual([f["id"] for f in chosen], ["a", "c"])
        self.assertEqual(chosen[0]["name"], name)
        self.assertIn("b" * 32, chosen[1]["name"])

    def test_cloud_bootstrap_reports_earliest_gap_without_requesting_history(self):
        drive = Mock()
        drive.staging_id = "staging"
        drive.service.files.return_value.get.return_value.execute.return_value = {"parents": ["archives"]}
        files = {
            "backtest_1minute_5year_archive.zip": {"md5Checksum": FROZEN_CANDLES[0]},
            "queue.sqlite": {"md5Checksum": FROZEN_CANDLES[1]},
            "quote_archive_complete.zip": {"md5Checksum": FROZEN_LEGACY},
        }
        drive._list_children.side_effect = lambda folder: files if folder == "archives" else {}
        _, _, windows = year_plan(2021)
        drive.archive_files = {}
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch("broker_history_cloud.remote_inputs", return_value={}),
            patch("broker_history_cloud.fetch") as fetch,
        ):
            bootstrap_years(drive, "output", "live", Path(tmp))
            fetch.assert_not_called()
            result = json.loads((Path(tmp) / "annual_history_status.json").read_text())
        self.assertEqual((result["next_year"], result["current_windows"], result["required_windows"]), (2021, 0, 4))
        self.assertEqual(len(result["missing"]), 4)

    def test_annual_release_waits_for_both_indices_and_clips_new_year(self):
        _, _, required = year_plan(2021)
        before = int(datetime.fromisoformat("2021-12-30T09:16:00+05:30").timestamp())
        after = int(datetime.fromisoformat("2022-01-03T09:16:00+05:30").timestamp())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            baseline = root / "baseline.duckdb"
            known = {}
            with duckdb.connect(str(baseline)) as db:
                init(db)
                for n in required:
                    for k in ("rolling", "dhan_spot", "dhan_coverage"):
                        db.execute("INSERT INTO imported_shards VALUES (?,?,?,2,2,'{}')", [k, n, "digest"])
                    sym = n.partition("_")[0]
                    for t in (before, after):
                        db.execute(
                            "INSERT INTO rolling VALUES (?, 'MONTH',1,'ATM','CE',?,2,3,1,2,10,20,100,101,15,'raw',?,1)",
                            [sym, t, n],
                        )
                    known["rolling", n[:-8]] = "md5"
            drive = Mock()
            drive._upload_file.return_value = {"md5Checksum": "bookhash"}
            self.assertEqual(publish_years(drive, "folder", {}, root, baseline, {}, known, {}), ({}, True))
            drive._upload_file.assert_not_called()
            receipt, done = publish_years(drive, "folder", {}, root, baseline, {}, known, known)
            self.assertFalse(done)
            name = "broker_history_2021.duckdb"
            self.assertEqual(set(receipt), {name})
            with tempfile.TemporaryDirectory() as next_run:
                next_receipt, done = publish_years(
                    drive,
                    "folder",
                    {name: {"md5Checksum": "bookhash"}, "2021-coverage.json": {"md5Checksum": "bookhash"}},
                    Path(next_run),
                    baseline,
                    receipt,
                    known,
                    known,
                )
                self.assertIn("broker_history_2022.duckdb", next_receipt)
                with duckdb.connect(str(Path(next_run) / "broker_history_2022.duckdb"), read_only=True) as partial:
                    self.assertEqual(
                        partial.execute(
                            "SELECT status,verified_dhan_windows,required_dhan_windows FROM release_scope"
                        ).fetchone(),
                        ("partial", 2, 26),
                    )
            self.assertEqual(drive._upload_file.call_count, 4)
            with duckdb.connect(str(root / name), read_only=True) as db:
                self.assertEqual(db.execute("SELECT count(*),max(minute) FROM rolling").fetchone(), (4, before))

    def test_provider_identity_and_missing_greeks(self):
        stats = Counter()
        obj = {
            "provider": "Upstox",
            "mode": "snapshot",
            "status": "partial",
            "day": DAY,
            "records": [
                {
                    "label": "NIFTY|" + EXP,
                    "retrieved_at": DAY + "T09:15:01+05:30",
                    "data": [
                        {
                            "strike_price": 100,
                            "expiry": EXP,
                            "underlying_key": "NSE_INDEX|Nifty 50",
                            "underlying_spot_price": 100,
                            "call_options": {
                                "instrument_key": "NSE_FO|1",
                                "market_data": {"bid_price": 3, "ask_price": 4},
                            },
                        }
                    ],
                }
            ],
        }
        row = list(quote_records(obj, "example", stats))[0]
        self.assertIsNone(row[10])
        self.assertEqual(row[11:13], (3, 4))
        obj["provider"] = "unlabelled"
        self.assertEqual(list(quote_records(obj, "example", stats)), [])
