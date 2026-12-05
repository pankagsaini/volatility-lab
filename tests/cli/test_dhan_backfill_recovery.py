"""Regression checks for interrupted historical backfills and read-only authorization checks."""
from contextlib import redirect_stdout
from datetime import date
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, Mock, patch

import dhan_options_downloader as worker


class WindowRecoveryTests(unittest.TestCase):
    def test_restores_validated_empty_day_even_in_repair_mode(self):
        start, end = date(2022, 1, 3), date(2022, 1, 4)
        _, _, request = list(worker.series("NIFTY", start, end, False))[1]
        empty = {"data": {"ce": {key: [] for key in ("timestamp", *worker.OPTION_FIELDS)}}}
        raw = json.dumps([{"request": request, "response": empty}]).encode()
        with tempfile.TemporaryDirectory() as temp:
            folder = Path(temp)
            (folder / (worker.digest(raw) + ".batch")).write_bytes(raw)
            with patch.object(worker, "call_api", side_effect=AssertionError("duplicate broker request")):
                item = worker.get_option_window(None, request, [str(start)], folder, repair=True)
        self.assertEqual(item["source_responses"], json.loads(raw))
        self.assertEqual(item["response"], empty)

    def test_http_200_account_error_halts_all_workers(self):
        session = Mock(headers={})
        response = session.request.return_value
        response.status_code = 200
        response.json.return_value = {"status": "failure", "errorCode": "DH-901"}
        with patch.object(worker, "request_pacer", create=True) as pacer:
            with self.assertRaises(worker.DhanHTTPError) as failure:
                worker.call_api(session, "charts/rollingoption", {})
            self.assertTrue(worker.stops_all_requests(failure.exception))
            self.assertFalse(worker.selector_error(failure.exception))
            pacer.halt.assert_called_once_with(failure.exception)
        session.request.assert_called_once()

    def test_manual_handoff_refuses_another_owner(self):
        owner = "colab:" + "a" * 32
        for observed in ["colab:" + "b"*32, "github-1:" + "a"*32, ""]:
            with self.subTest(observed=observed), patch.object(worker, "read_owner", return_value=("r", observed)):
                docs = Mock()
                with self.assertRaisesRegex(RuntimeError, "does not match"):
                    with worker.exclusive_writer(docs, "doc", "local", stopped_colab=worker.colab_handoff(owner)):
                        self.fail("acquired another writer")
                docs.batchUpdate.assert_not_called()


class AccessTests(unittest.TestCase):
    def setUp(self):
        discovery = Mock()
        self.files = discovery.build.return_value.files.return_value
        self.enterContext(patch.dict(sys.modules, {"googleapiclient.discovery": discovery}))
        self.session = self.enterContext(patch.object(worker, "open_dhan_session_from_env",
                                                      return_value=MagicMock())).return_value.__enter__.return_value
        self.enterContext(patch.object(worker, "read_owner", return_value=("version", "")))
        self.folder = {"id": "existing-history", "capabilities": {"canAddChildren": True}}
        self.archive = {"name": "NIFTY_2021-11-27_2021-12-27.zip", "size": "123"}

    def list_responses(self, *batches):
        self.files.list.side_effect = [Mock(execute=Mock(return_value=b)) for b in batches]

    def test_preflight_reads_all_pages_without_acquiring_lock_or_writing(self):
        self.list_responses({"files": [self.folder]}, {"files": [], "nextPageToken": "p2"},
                            {"files": [self.archive]})
        self.session.get.return_value.status_code = 200
        self.session.get.return_value.json.return_value = {"dataPlan": "Active"}
        with redirect_stdout(StringIO()) as out:
            worker.check_access("staging", None, Mock(), "lock")
        self.assertIn("1/122", out.getvalue())
        self.assertEqual({c[0] for c in self.files.method_calls}, {"list"})
        self.session.get.assert_called_once()

    def test_invisible_existing_data_blocks_and_inactive_entitlement_fails(self):
        self.list_responses({"files": [self.folder]}, {"files": []})
        with self.assertRaisesRegex(RuntimeError, "invisible"):
            worker.check_access("staging", None, Mock(), "lock")
        self.session.get.assert_not_called()
        self.list_responses({"files": [self.folder]}, {"files": [self.archive]})
        self.session.get.return_value.status_code = 200
        self.session.get.return_value.json.return_value = {"status": "failure"}
        with self.assertRaisesRegex(RuntimeError, "subscription"):
            worker.check_access("staging", None, Mock(), "lock")
