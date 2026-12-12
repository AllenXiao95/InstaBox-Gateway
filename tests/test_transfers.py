"""Offline transfer contracts. Guest snippets run in a fresh local directory."""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from instabox_gateway.drive import Drive, FOLDER, READ, SHORTCUT, WRITE
from instabox_gateway.errors import GatewayError
from instabox_gateway.files import Files, checked_path
from instabox_gateway.store import Store
from instabox_gateway.workspaces import Workspaces


def guest(body):
    result = subprocess.run([sys.executable, *body["argv"][1:]], input=body.get("stdin"),
                            text=True, capture_output=True, timeout=10)
    return dict(outcome="NONZERO" if result.returncode else "SUCCEEDED",
                result=dict(stdout=result.stdout, stderr=result.stderr, truncated=False))


class Transfers(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.store = Store(self.root / "database", "test-secret-password", create=True)
        self.addCleanup(self.store.close)
        self.g = SimpleNamespace(store=self.store, tasks=Mock(), workspaces=Mock(), execute=guest)
        self.files = Files(self.g)
        with patch.dict(os.environ, {"IGW_GOOGLE_OAUTH_CLIENT_FILE": "", "IGW_UPSTREAM_PROXY": ""}):
            self.drive = Drive(self.g)
        self.drive._save_secret("connection", dict(id="c", scopes=[READ, WRITE]))
        self.drive.http = Mock()
        self.drive.request = Mock()
        self.store.put("drive_selection", "s", dict(id="s", access="read", connectionId="c",
                                                    fileId="a", mimeType="text/plain"))
        self.meta = dict(id="a", name="note", version="1", mimeType="text/plain",
                         capabilities={"canDownload": True}, size="3", sha256Checksum=hashlib.sha256(b"abc").hexdigest())
        self.drive.metadata = Mock(return_value=self.meta)

    def test_guest_and_local_directory_pages_match(self):
        for i in range(101):
            (self.root / str(i)).touch()
        for offset in (0, 100):
            page = self.files.local(str(self.root), offset)
            remote = Workspaces(self.g)._list_files("b", str(self.root), ".", str(self.root), offset)
            for key in ("entries", "nextOffset"):
                self.assertEqual(page[key], remote[key])
        self.assertEqual(len(page["entries"]), 2)
        self.assertIsNone(page["nextOffset"])

    def test_owner_can_use_linked_root_but_never_child_links(self):
        root = self.root / "data"
        real = self.root / "real"
        real.mkdir()
        (real / "file").touch()
        try:
            root.symlink_to(real, target_is_directory=True)
            (real / "link").symlink_to(real / "file")
        except OSError:
            self.skipTest("Symbolic links unavailable")
        args = (self.g, "b", str(root))
        self.assertEqual(checked_path(*args, "file", False, "denied", allow_root_link=True), str(root) + "/file")
        with self.assertRaisesRegex(GatewayError, "denied"):
            checked_path(*args, "file", False, "denied")
        with self.assertRaisesRegex(GatewayError, "denied"):
            checked_path(*args, "link", False, "denied", allow_root_link=True)

    def test_unsafe_paths_never_execute(self):
        self.g.execute = Mock()
        for path in ("../escape", "file/../a", "/data/a", ".", "./a", "a//b", "a/"):
            with self.subTest(path=path), self.assertRaisesRegex(GatewayError, "file_path_denied"):
                self.files.remote_path("b", path)
        self.g.execute.assert_not_called()

    def test_download_requires_completion_and_atomic_no_overwrite(self):
        for mode in ("empty", "ok", "incomplete", "cancel", "race"):
            with self.subTest(mode=mode):
                destination, part = self.root / mode, self.root / (mode + ".part")
                data = b"" if mode == "empty" else b"x" * 65537
                audit = dict(id="r", expectedBytes=len(data) + (mode == "incomplete"), bytesTransferred=0)
                self.g._download = Mock(return_value=nullcontext((io.BytesIO(data), audit)))
                event = threading.Event()
                if mode == "cancel":
                    event.set()
                if mode == "race":
                    destination.write_bytes(b"existing")
                row = dict(id=mode, bindingId="b", temporary=str(part), destination=str(destination),
                           path="/data/file", bytes=0, submissionId="private", submissionHash="hidden")
                self.files._download(row, event)
                self.assertFalse({"temporary", "submissionId", "submissionHash"} & self.files.public(row).keys())
                self.assertFalse(part.exists())
                if mode in ("empty", "ok"):
                    self.assertEqual(destination.read_bytes(), data)
                    self.assertEqual(row["sha256"], hashlib.sha256(data).hexdigest())
                    self.assertEqual(audit["bytesTransferred"], len(data))
                elif mode == "race":
                    self.assertEqual(row["error"], "local_file_exists")
                    self.assertEqual(destination.read_bytes(), b"existing")
                else:
                    self.assertEqual(row["error"], "download_cancelled" if mode == "cancel" else "incomplete_download")
                    self.assertFalse(destination.exists())

    def test_drive_checks_integrity_and_revalidates_after_read(self):
        for error, data in (("drive_content_mismatch", b"abd"), ("incomplete_download", b"a"),
                            ("drive_source_changed", b"abc")):
            after = dict(self.meta, version="2" if error == "drive_source_changed" else "1")
            self.drive.metadata.side_effect = [self.meta, after]
            self.drive.request.return_value = io.BytesIO(data), {"Content-Length": "3"}
            with self.subTest(error=error), self.assertRaisesRegex(GatewayError, error):
                with self.drive.content("s", "a") as (_, reader):
                    reader.read()

    def test_selected_content_never_follows_shortcuts_or_parent_cycles(self):
        selection = dict(fileId="root", mimeType=FOLDER, connectionId="c")
        for mime, error in ((SHORTCUT, "drive_shortcut_unsupported"), ("text/plain", "drive_selection_denied")):
            self.drive.metadata.return_value = dict(id="a", mimeType=mime, parents=["a"])
            with self.assertRaisesRegex(GatewayError, error):
                self.drive.selected_file(selection, "a")

    def test_resumable_upload_reconciles_and_redacts_session(self):
        self.store.put("drive_selection", "u", dict(fileId="f", connectionId="c", access="upload"))
        folder = dict(id="f", mimeType=FOLDER, capabilities={"canAddChildren": True}, isAppAuthorized=True)
        self.drive.metadata.side_effect = [folder, folder,
                                           dict(parents=["f"], size="3", md5Checksum=hashlib.md5(b"abc").hexdigest())]
        location = "https://www.googleapis.com/upload/drive/v3/files?upload_id=private"
        self.drive.request.side_effect = [
            ({"ids": ["generated"]}, {}), (b"", {"Location": location}), GatewayError("drive_network_error"),
            (b"", {"X-IGW-Response-Status": "308", "Range": "bytes=0-1"}),
            (b"", {"X-IGW-Response-Status": "201"})]
        def upload(data=b"abc"):
            return self.drive.upload("u", "note", data, "submission")
        failed = upload()
        self.assertEqual(failed["status"], "unknown")
        self.assertNotIn("encryptedSession", failed)
        self.assertNotIn(location, json.dumps(self.store.rows("drive_upload")))
        with self.assertRaisesRegex(GatewayError, "idempotency_conflict"):
            upload(b"different")
        verified = upload()
        self.assertEqual(verified["status"], "verified")
        self.assertEqual(self.drive.request.call_args.kwargs["data"], b"c")
        self.assertEqual(upload(), verified)
        self.assertEqual(self.drive.request.call_count, 5)

    def test_restart_blocks_interrupted_import_and_marks_upload_unknown(self):
        self.store.put("drive_upload", "u", dict(id="u", status="sending"))
        self.store.put("drive_import", "t", dict(id="t", status="running"))
        notified = threading.Event()
        self.g.tasks.notify.side_effect = lambda row: notified.set()
        self.drive.start_monitor()
        try:
            self.assertTrue(notified.wait(5))
        finally:
            self.drive.close()
        self.assertEqual(self.store.get("drive_upload", "u")["status"], "unknown")
        self.assertEqual(self.store.get("drive_import", "t")["status"], "blocked")
        self.drive.request.assert_not_called()

    def test_snapshot_verified_then_reconciled_without_overwrite(self):
        self.store.put("binding", "b", dict(accountId="acc", machineId="m"))
        ws = self.g.workspaces
        ws.get.return_value = dict(id="w", bindingId="b", remoteRoot=str(self.root))
        ws.execute.side_effect = lambda ident, body: guest(body)
        ws.file_path.side_effect = lambda ident, path: ({"bindingId": "b"}, str(self.root) + "/" + path)
        self.g.upload = Mock(side_effect=lambda target, path, reader, size: Path(path).write_bytes(reader.read(size)))
        self.g.file = Mock()
        self.drive.request.return_value = io.BytesIO(b"abc"), {}
        job = self.drive.submit(dict(selectionId="s", workspaceId="w"), "submission")
        self.drive._run(job)
        destination = self.root / job["destination"] / "note--a"
        self.assertEqual(job["status"], "succeeded")
        self.assertEqual(destination.read_bytes(), b"abc")
        self.drive._run(job)
        self.assertEqual(job["verification"], "verified")
        destination.write_bytes(b"changed")
        self.drive._run(job)
        self.assertEqual(job["error"], "drive_destination_conflict")
        self.assertEqual(destination.read_bytes(), b"changed")
        self.g.upload.assert_called_once()
