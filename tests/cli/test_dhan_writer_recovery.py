"""Offline tests for orphaned GitHub writers and Drive authorization diagnostics."""
import os
import sys
import unittest
from unittest.mock import Mock, patch

import requests

import dhan_options_downloader as worker


class WriterRecoveryTests(unittest.TestCase):
    repository = "example/volatility-lab"
    legacy = "github-1234:" + "a" * 32
    previous = "github-1234-attempt-2:" + "a" * 32

    def setUp(self):
        env = patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": self.repository}, clear=True)
        self.addCleanup(env.stop)
        env.start()
        self.get = self.enterContext(patch.object(worker.requests, "get"))
        self.response = self.get.return_value
        self.response.status_code = 200
        self.run = {"id": 1234, "run_attempt": 2, "path": ".github/workflows/dhan-options-backfill.yml",
                    "repository": {"full_name": self.repository}, "status": "completed"}
        self.response.json.return_value = self.run

    def test_recovers_completed_legacy_run_and_specific_attempt(self):
        for owner, suffix in [(self.legacy, "/actions/runs/1234"),
                              (self.previous, "/actions/runs/1234/attempts/2")]:
            with self.subTest(owner=owner):
                self.assertTrue(worker.finished_github_writer(owner))
                self.assertEqual(self.get.call_args.args[0], f"https://api.github.com/repos/{self.repository}{suffix}")

    def test_recovery_writer_requires_its_exact_completed_attempt(self):
        self.run.update(path=".github/workflows/dhan-backtest-recovery.yml", conclusion="cancelled")
        self.assertTrue(worker.finished_github_writer(self.previous))
        self.assertFalse(worker.finished_github_writer(self.legacy))
        self.run["run_attempt"] = 3
        self.assertFalse(worker.finished_github_writer(self.previous))
        self.run.update(run_attempt=2, status="in_progress")
        self.assertFalse(worker.finished_github_writer(self.previous))

    def test_colab_unknown_and_local_are_never_recovered(self):
        for owner in ["colab-1234:" + "0" * 32, "github-local:" + "0" * 32, "github-1234:oops", "old-run"]:
            self.assertFalse(worker.finished_github_writer(owner))
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "false"}):
            self.assertFalse(worker.finished_github_writer(self.previous))
        self.get.assert_not_called()

    def test_identity_and_terminal_status_required(self):
        for override in [{"status": "in_progress"}, {"status": "queued"}, {"run_attempt": 3}, {"id": 987},
                         {"repository": {"full_name": "another/volatility-lab"}}, {"path": "other.yml"}]:
            with self.subTest(override=override):
                self.response.json.return_value = self.run | override
                self.assertFalse(worker.finished_github_writer(self.previous))
        self.response.status_code = 404
        self.assertFalse(worker.finished_github_writer(self.previous))
        self.response.status_code = 403
        self.response.raise_for_status.side_effect = requests.HTTPError("API rate limited")
        with self.assertRaises(requests.HTTPError):
            worker.finished_github_writer(self.previous)

    def test_revision_guarded_replacement_and_release(self):
        docs = Mock()
        state = {"value": self.previous, "revision": "r0"}
        def change(*, documentId, body):
            self.assertEqual(documentId, "doc")
            self.assertEqual(body["writeControl"]["requiredRevisionId"], state["revision"])
            value = state["value"]
            operations = body["requests"]
            self.assertEqual(operations[0], {"deleteContentRange": {"range": {"startIndex": 1, "endIndex": 1 + len(value)}}})
            if len(operations) == 2:
                state["value"] = operations[1]["insertText"]["text"]
                state["revision"] = "r1"
            else:
                state.update(value="", revision="r2")
            return Mock()
        docs.batchUpdate.side_effect = change
        with patch.object(worker, "read_owner", side_effect=lambda *args: (state["revision"], state["value"])):
            with worker.exclusive_writer(docs, "doc", "github-999-attempt-1") as acquired:
                self.assertTrue(acquired)
                self.assertEqual(worker.WRITER_OWNER, state["value"])
                self.assertTrue(state["value"].startswith("github-999-attempt-1:"))
        self.assertEqual(state, {"revision": "r2", "value": ""})

    def test_another_writer_won_revision_race(self):
        docs = Mock()
        docs.batchUpdate.return_value.execute.side_effect = RuntimeError("stale revision")
        with patch.object(worker, "read_owner", side_effect=[("r0", self.previous), ("r1", "colab-active")]):
            with worker.exclusive_writer(docs, "doc", "github-999-attempt-1") as acquired:
                self.assertFalse(acquired)
        self.assertEqual(docs.batchUpdate.call_count, 1)


class DriveAuthTests(unittest.TestCase):
    def test_permanent_authorization_error_names_recovery_secrets(self):
        class RefreshError(Exception):
            pass
        auth = Mock()
        auth.exceptions.RefreshError = RefreshError
        creds = Mock()
        modules = {"google.auth.exceptions": auth.exceptions, "google.auth.transport.requests": Mock(),
                   "google.oauth2.credentials": creds}
        env = {"DHAN_DRIVE_REFRESH_TOKEN": "sensitive-test-input", "DHAN_DRIVE_CLIENT_ID": "test-client",
               "DHAN_DRIVE_CLIENT_SECRET": "test-secret"}
        with patch.dict(sys.modules, modules), patch.dict(os.environ, env):
            for error in ["invalid_grant", "unauthorized_client", "invalid_client"]:
                with self.subTest(error=error):
                    creds.Credentials.return_value.refresh.side_effect = RefreshError("sensitive-test-input", {"error": error})
                    with self.assertRaisesRegex(RuntimeError, f"Google Drive OAuth failed \\({error}\\)") as caught:
                        worker.drive_credentials()
                    self.assertIn("DHAN_DRIVE_REFRESH_TOKEN", str(caught.exception))
                    self.assertNotIn("sensitive-test-input", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
