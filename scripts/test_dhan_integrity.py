"""Offline regression tests for the two-stage integrity workflow."""

from datetime import date, datetime, timedelta
import json
import shutil
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile

import dhan_integrity as audit
import dhan_options_downloader as worker


class TargetedTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.left = date(2022, 1, 3)
        self.right = self.left + timedelta(days=2)
        self.path = self.root / f"NIFTY_{self.left}_{self.right}.zip"
        self.clock = int(datetime(2022, 1, 3, 9, 15, tzinfo=worker.IST).timestamp())
        self.normal = [self.clock + day * 86400 + i * 60 for day in range(2) for i in range(40)]
        scope = list(worker.series("NIFTY", self.left, self.right, False))
        self.keys = ["MONTH_1_ATM_CALL", "MONTH_1_ATM+1_CALL", "MONTH_1_ATM-1_CALL", "MONTH_3_ATM+3_PUT"]
        self.scope = [x for x in scope if x[0] in {"spot", *self.keys}]
        self.scope_patch = patch.object(worker, "series", return_value=self.scope)
        self.scope_patch.start()
        self.addCleanup(self.scope_patch.stop)
        self.plan_scope = patch.object(audit, "archive_names", return_value=[self.path.name])
        self.plan_scope.start()
        self.addCleanup(self.plan_scope.stop)

    def response(self, req, times, invalid=False):
        spot = req["instrument"] == "INDEX"
        cols = worker.SPOT_FIELDS if spot else worker.OPTION_FIELDS
        data = {field: [100] * len(times) for field in cols}
        data["timestamp"] = times
        if invalid:
            data["iv"][0] = 0
        if spot:
            return data
        return {"data": {"ce" if req["drvOptionType"] == "CALL" else "pe": data}}

    def write_archive(self, *, damage=None, embedded=False, wrong_side=False):
        manifest = dict(
            plan_hash=worker.digest(json.dumps([worker.VERSION, self.scope], sort_keys=True).encode()),
            sha256={},
            coverage={},
        )
        with ZipFile(self.path, "w") as z:
            for key, endpoint, req in self.scope:
                times = list(self.normal)
                if key == "spot":
                    times.insert(0, self.clock - 60)
                elif key == self.keys[0]:
                    times = times[:40]  # A whole missing day next to a liquid session.
                elif key == self.keys[-1]:
                    times = times[::20]
                reply = self.response(req, times, invalid=key == self.keys[1])
                body = dict(provider="Dhan", request=req, endpoint=endpoint, response=reply)
                if embedded and key == self.keys[0]:
                    daily = worker.daily_request(req, "2022-01-04")
                    daily.update(securityId=str(req["securityId"]), expiryCode=str(req["expiryCode"]))
                    if wrong_side:
                        daily["drvOptionType"] = "PUT"
                    body["source_responses"] = [dict(request=daily, response=self.response(daily, []))]
                raw = json.dumps(body).encode()
                manifest["coverage"][key] = worker.measure(reply, endpoint, req)
                manifest["sha256"][key] = worker.digest(raw)
                z.writestr(key + ".json", raw if key != damage else raw[:30])
            z.writestr("manifest.json", json.dumps(manifest))

    def test_classification_and_embedded_empty_response(self):
        self.write_archive()
        with patch.object(worker, "call_api", side_effect=AssertionError("offline audit called Dhan")):
            _, summary, targets = audit.audit_window(self.path)
        self.assertEqual(summary["shared_spot_minutes"], 1)
        self.assertEqual(summary["invalid_iv_rows"], 1)
        self.assertEqual(summary["illiquid_missing_minutes"], 76)
        self.assertEqual(summary["recoverable_block_minutes"], 40)
        self.assertEqual(targets, {self.keys[0]: {"days": ["2022-01-04"]}})
        self.write_archive(embedded=True)
        _, summary, targets = audit.audit_window(self.path)
        self.assertEqual((targets, summary["already_attempted_days"]), ({}, 1))

    def test_conflicting_supplemental_receipt_cannot_schedule_a_member_rebuild(self):
        self.write_archive(embedded=True, wrong_side=True)
        with (
            self.assertRaisesRegex(ValueError, "inconsistent supplemental receipt"),
            patch.object(worker, "call_api", side_effect=AssertionError("unplanned broker call")),
        ):
            audit.audit_window(self.path)

    def test_interior_blocks_require_consecutive_traded_siblings(self):
        day = (self.left - audit.EPOCH).days
        full = (1 << 60) - 1
        hole = ((1 << 16) - 1) << 22
        members = {}
        for key, _, req in self.scope:
            if key == "spot":
                continue
            mask = full ^ hole if key == self.keys[0] else full
            members[key] = dict(request=req, present={day: mask}, traded={day: mask}, invalid_iv=0)
        targets, counts = audit.classify({day: full}, members)
        self.assertEqual(targets, {self.keys[0]: [str(self.left)]})
        self.assertEqual(counts["recoverable_block_minutes"], 16)
        members[self.keys[1]]["traded"][day] ^= 1 << 29
        self.assertEqual(audit.classify({day: full}, members)[0], {})

    def test_only_planned_calls_cache_reuse_and_stale_plan(self):
        self.write_archive()
        key = self.keys[0]
        _, summary, targets = audit.audit_window(self.path)
        req = next(r for k, _, r in self.scope if k == key)
        expected = worker.daily_request(req, "2022-01-04")
        plan = dict(
            schema=audit.SCHEMA,
            audited_windows=1,
            estimated_requests=1,
            windows={self.path.name: dict(sha256=summary["sha256"], series=targets)},
        )
        self.assertEqual(audit.validate_plan(plan), 1)
        bad = {key: {"days": ["2022-01-03"]}}
        with patch.object(worker, "call_api") as api:
            with self.assertRaisesRegex(ValueError, "verified gaps"):
                audit.apply_window(self.path, bad, summary["sha256"], "plan", None)
            with self.assertRaisesRegex(ValueError, "Stale"):
                audit.apply_window(self.path, targets, "0" * 64, "plan", None)
            api.assert_not_called()
        cache = self.root / (self.path.stem + ".integrity.in-progress")
        cache.mkdir()
        received = dict(request=expected, response=self.response(expected, self.normal[40:]))
        blob = json.dumps(received)
        name = worker.digest(json.dumps(expected, sort_keys=True).encode()) + ".json"
        (cache / name).write_text(json.dumps(dict(payload=blob, sha256=worker.digest(blob.encode()))))
        _, new_summary, cached_targets = audit.audit_window(self.path)
        self.assertEqual(new_summary["estimated_requests"], 0)
        with patch.object(worker, "call_api", side_effect=AssertionError("cached request replayed")):
            audit.apply_window(self.path, cached_targets, summary["sha256"], "plan", None)
        with ZipFile(self.path) as z:
            body = json.loads(z.read(key + ".json"))
            self.assertEqual(body["quality_responses"][0], received)
            self.assertEqual(body["original_response"], self.response(req, self.normal[:40]))
        self.assertEqual(audit.audit_window(self.path)[2], {})

    def test_corrupted_member_reconstructed_and_original_preserved(self):
        key = self.keys[1]
        self.write_archive(damage=key)
        _, summary, targets = audit.audit_window(self.path)
        self.assertTrue(targets[key]["rebuild_member"])
        original = self.path.read_bytes()
        expected_days = [str(self.left), "2022-01-04"]

        def fetch(_, endpoint, req):
            self.assertEqual(req["strike"], "ATM+1")
            self.assertEqual(req["expiryFlag"], "MONTH")
            day = req["fromDate"]
            i = expected_days.index(day)
            return self.response(req, self.normal[i * 40 : (i + 1) * 40])

        with patch.object(worker, "call_api", side_effect=fetch) as api:
            audit.apply_window(self.path, {key: targets[key]}, summary["sha256"], "plan", Mock())
        self.assertEqual([c.args[2]["fromDate"] for c in api.call_args_list], expected_days)
        self.assertEqual(next(self.root.glob("*.rejected")).read_bytes(), original)
        self.assertEqual(audit.audit_window(self.path)[1]["corrupt_members"], {})

    def test_dry_run_needs_neither_drive_nor_broker_credentials(self):
        self.write_archive()
        _, summary, targets = audit.audit_window(self.path)
        plan = dict(
            schema=audit.SCHEMA,
            audited_windows=1,
            estimated_requests=1,
            windows={self.path.name: dict(sha256=summary["sha256"], series=targets)},
        )
        path = self.root / "plan.json"
        path.write_text(json.dumps(plan))
        args = Mock(offline_audit=None, repair_plan=path, dry_run=True)
        with (
            patch.object(worker, "drive_credentials", side_effect=AssertionError("Drive during local dry run")),
            patch.object(worker, "open_dhan_session_from_env", side_effect=AssertionError("Dhan during dry run")),
        ):
            audit.run(args)
        plan["estimated_requests"] = 2
        with self.assertRaisesRegex(ValueError, "request count"):
            audit.validate_plan(plan)

    def test_corrupt_spot_uses_manifest_dates_and_intraday_boundaries(self):
        self.write_archive(damage="spot")
        _, summary, targets = audit.audit_window(self.path)
        self.assertEqual(set(targets), {"spot"})
        self.assertTrue(summary["shared_clock_provisional"])
        days = targets["spot"]["days"]
        self.assertEqual(days, ["2022-01-03", "2022-01-04"])

        def fetch(_, endpoint, req):
            self.assertEqual(endpoint, "charts/intraday")
            day = req["fromDate"][:10]
            i = days.index(day)
            self.assertEqual((req["fromDate"], req["toDate"]), (day + " 00:00:00", day + " 23:59:59"))
            return self.response(req, self.normal[40 * i : 40 * (i + 1)])

        with patch.object(worker, "call_api", side_effect=fetch) as api:
            audit.apply_window(self.path, targets, summary["sha256"], "plan", None)
        self.assertEqual(api.call_count, 2)
        _, recovered, followup = audit.audit_window(self.path)
        self.assertFalse(recovered["shared_clock_provisional"])
        self.assertEqual(set(followup), {self.keys[0]})

    def test_empty_target_receipt_survives_reaudit_and_is_never_requested_twice(self):
        self.write_archive()
        _, summary, targets = audit.audit_window(self.path)
        req = next(r for k, _, r in self.scope if k == self.keys[0])
        daily = worker.daily_request(req, "2022-01-04")
        with patch.object(worker, "call_api", return_value=self.response(daily, [])) as api:
            audit.apply_window(self.path, targets, summary["sha256"], "plan", None)
            api.assert_called_once_with(None, "charts/rollingoption", daily)
        _, residual, targets = audit.audit_window(self.path)
        self.assertEqual(targets, {})
        self.assertEqual(residual["already_attempted_days"], 1)
        self.assertEqual(residual["recoverable_block_minutes"], 40)

    def test_hosted_replay_after_zip_commit_reuses_the_published_revision(self):
        self.write_archive()
        _, summary, targets = audit.audit_window(self.path)
        plan = {"windows": {self.path.name: {"sha256": summary["sha256"], "series": targets}}}
        root = self.root / "runner"
        local = root / "windows"
        local.mkdir(parents=True)
        mirror = Mock(history_name="windows", archive_files={self.path.name: {"md5Checksum": "before"}})
        mirror._list_children.return_value = {}
        mirror.restore_archive.side_effect = lambda _, dest: shutil.copyfile(self.path, dest)

        def publish(history, name, *_args, **_kwargs):
            shutil.copyfile(history / name, self.path)
            mirror.archive_files[name]["md5Checksum"] = "after"

        mirror.publish_window.side_effect = publish
        req = next(r for k, _, r in self.scope if k == self.keys[0])
        session = Mock(headers={"access-token": "test.eyJjbGllbnRJZCI6IjEifQ.signature"})
        with (
            patch.object(worker, "RUN_DEADLINE", float("inf")),
            patch.object(worker, "open_dhan_session_from_env", return_value=session),
            patch.object(worker, "call_api", return_value=self.response(req, self.normal[40:])) as api,
        ):
            audit.apply_hosted(plan, "pinned", root, mirror, dry_run=True)
            api.assert_not_called()
            mirror.publish_window.assert_not_called()
            audit.apply_hosted(plan, "pinned", root, mirror)
            (root / "options-integrity.json").unlink()  # Simulate a crash after ZIP publication.
            audit.apply_hosted(plan, "pinned", root, mirror)
            audit.apply_hosted(plan, "pinned", root, mirror)
        api.assert_called_once()
        mirror.publish_window.assert_called_once()
        row = json.loads((root / "options-integrity.json").read_bytes())[self.path.name]
        self.assertEqual((row["signature"], row["targeted_repair_sha256"]), ("after", "pinned"))
