"""Drive checkpoint writes with lost acknowledgements and partial uploads."""
import hashlib
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import dhan_options_downloader as worker


class DriveError(Exception):
    def __init__(self, status):
        super().__init__(status)
        self.resp = SimpleNamespace(status=status)


class DriveUploadRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(sys.modules, {
            "googleapiclient.errors": SimpleNamespace(HttpError=DriveError),
            "googleapiclient.http": SimpleNamespace(MediaIoBaseUpload=Mock()),
        }))
        self.sleep = self.enterContext(patch.object(worker, "sleep"))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / "options-run-status.json"
        self.path.write_bytes(b"confirmed payload")
        self.mirror = worker.DriveMirror.__new__(worker.DriveMirror)
        self.mirror.service = Mock()
        self.mirror.unused_file_ids = []
        self.files = self.mirror.service.files.return_value
        self.files.generateIds.return_value.execute.return_value = {"ids": ["spare", "reserved"]}

    def item(self, file_id="existing", **overrides):
        content = self.path.read_bytes()
        return dict(id=file_id, name=self.path.name, parents=["stage"], trashed=False,
                    mimeType="application/json", size=str(len(content)),
                    md5Checksum=hashlib.md5(content).hexdigest()) | overrides

    def update(self):
        return self.mirror._upload_file("stage", self.path, children={
            self.path.name: self.item(md5Checksum="old")})

    def test_acknowledgement_lost_after_status_update(self):
        self.files.update.return_value.execute.side_effect = TimeoutError("read timed out")
        self.files.get.return_value.execute.return_value = self.item()
        self.assertEqual(self.update(), self.item())
        self.assertEqual(self.files.get.call_args.kwargs["fileId"], "existing")
        self.files.update.assert_called_once()
        self.files.generateIds.assert_not_called()
        self.sleep.assert_not_called()

    def test_upload_mode_at_small_file_limit(self):
        media = sys.modules["googleapiclient.http"].MediaIoBaseUpload
        for size, resumable in [(0, False), (5_000_000, False), (5_000_001, True)]:
            with self.subTest(size=size):
                self.path.write_bytes(b"x" * size)
                self.files.update.return_value.execute.return_value = self.item()
                self.assertEqual(self.update(), self.item())
                self.assertEqual(media.call_args.kwargs["resumable"], resumable)

    def test_uncommitted_update_retries_same_id(self):
        self.files.update.return_value.execute.side_effect = [TimeoutError(), self.item()]
        self.files.get.return_value.execute.return_value = self.item(md5Checksum="old")
        self.assertEqual(self.update(), self.item())
        self.assertEqual([call.kwargs["fileId"] for call in self.files.update.call_args_list], ["existing"] * 2)
        self.files.create.assert_not_called()
        self.sleep.assert_called_once()

    def test_create_retries_same_reserved_id_through_404_and_409(self):
        item = self.item("reserved")
        self.files.create.return_value.execute.side_effect = [TimeoutError(), DriveError(409)]
        self.files.get.return_value.execute.side_effect = [DriveError(404), item]
        self.assertEqual(self.mirror._upload_file("stage", self.path, children={}), item)
        self.assertEqual([call.kwargs["body"]["id"] for call in self.files.create.call_args_list], ["reserved"] * 2)
        self.assertEqual([call.kwargs["fileId"] for call in self.files.get.call_args_list], ["reserved"] * 2)
        self.assertEqual(self.mirror._new_file_id(), "spare")
        self.files.generateIds.assert_called_once()

    def test_probe_timeout_retries_same_reserved_id(self):
        item = self.item("reserved")
        self.files.create.return_value.execute.side_effect = [TimeoutError(), item]
        self.files.get.return_value.execute.side_effect = TimeoutError()
        self.assertEqual(self.mirror._upload_file("stage", self.path, children={}), item)
        self.assertEqual([call.kwargs["body"]["id"] for call in self.files.create.call_args_list], ["reserved"] * 2)

    def test_reconciled_create_checks_identity_checksum_and_size(self):
        for incorrect, expected_error in [({"md5Checksum": "different"}, OSError), ({"size": "0"}, OSError),
                                          ({"parents": ["elsewhere"]}, ValueError), ({"trashed": True}, ValueError),
                                          ({"name": "unrelated"}, ValueError), ({"id": "wrong"}, ValueError)]:
            with self.subTest(incorrect=incorrect):
                self.mirror.unused_file_ids = ["reserved"]
                self.files.create.return_value.execute.side_effect = TimeoutError()
                self.files.get.return_value.execute.return_value = self.item("reserved", **incorrect)
                with self.assertRaises(expected_error):
                    self.mirror._upload_file("stage", self.path, children={})
        self.files.update.assert_not_called()
        self.sleep.assert_not_called()

    def test_persistent_timeout_is_bounded_and_permission_denial_propagates(self):
        self.files.update.return_value.execute.side_effect = TimeoutError()
        self.files.get.return_value.execute.return_value = self.item(md5Checksum="old")
        with self.assertRaises(TimeoutError):
            self.update()
        self.assertEqual(self.files.update.call_count, 3)
        self.files.reset_mock()
        self.files.update.return_value.execute.side_effect = DriveError(403)
        with self.assertRaises(DriveError):
            self.update()
        self.files.get.assert_not_called()
        self.files.update.assert_called_once()

    def test_flush_checks_existing_partial_size_and_hash(self):
        for mismatch in [{}, {"size": "0"}, {"md5Checksum": "different"}]:
            with self.subTest(mismatch=mismatch):
                self.files.reset_mock()
                self.mirror._list_children = Mock(return_value={self.path.name: self.item(**mismatch)})
                self.files.update.return_value.execute.return_value = self.item()
                self.mirror._push_tree(self.root, "stage")
                self.assertEqual(self.files.update.call_count, int(bool(mismatch)))
                self.files.create.assert_not_called()

    def test_ambiguous_folder_create_reuses_reserved_id(self):
        folder = self.item("reserved", name="partial.days", mimeType=worker.DriveMirror.FOLDER_MIME)
        self.mirror._list_children = Mock(return_value={})
        self.files.create.return_value.execute.side_effect = TimeoutError()
        self.files.get.return_value.execute.return_value = folder
        self.assertEqual(self.mirror._ensure_folder("stage", "partial.days"), "reserved")
        self.assertEqual(self.files.create.call_args.kwargs["body"]["id"], "reserved")
        self.files.create.assert_called_once()
