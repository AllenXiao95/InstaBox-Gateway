"""Offline contracts for workspace checks, task dispatch and the guest runner."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock, patch

from instabox_gateway.errors import GatewayError
from instabox_gateway.store import Store
from instabox_gateway.tasks import Tasks
from instabox_gateway.workspaces import Workspaces


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = Store(directory.name, "only-for-testing", create=True)
        self.addCleanup(store.close)
        store.put("binding", "b_1", dict(id="b_1", accountId="a_1", machineId="m_1"))
        store.put("workspace", "w_1", dict(id="w_1", bindingId="b_1", remoteRoot="/data/project"))
        self.g = Mock(store=store)
        self.g.settings.return_value = {"fileRoot": "/data"}
        self.g.workspaces = Workspaces(self.g)
        self.tasks = Tasks(self.g)

    def test_no_remote_call_for_invalid_paths_or_git_commands(self):
        for path in ("..", ".", "/tmp", "a/./b", "a//b", "a/../b", "dir/"):
            with self.subTest(path=path), self.assertRaisesRegex(GatewayError, "workspace_path_denied"):
                self.g.workspaces.file_path("w_1", path)
        with self.assertRaisesRegex(GatewayError, "workspace_target_conflict"):
            self.g.workspaces.execute("w_1", {"target": {"bindingId": "b_2"}})
        with self.assertRaisesRegex(GatewayError, "git_readonly_arguments_required"):
            self.g.workspaces.execute("w_1", {"argv": ["checkout", "other"]}, "git")
        self.g.execute.assert_not_called()

    def test_unknown_launch_is_not_replayed_even_by_concurrent_submitters(self):
        self.g.workspaces.probe = Mock(return_value={"git": None})
        body = {"workspaceId": "w_1", "argv": ["build", "private-input"]}

        def interrupted(row, action):
            self.assertEqual(action, "start")
            self.assertEqual(self.tasks.get(row["id"])["dispatch"], "unknown")
            raise GatewayError("upstream_network_error", 502, outcome="UNKNOWN")

        with patch.object(self.tasks, "call", side_effect=interrupted) as call, ThreadPoolExecutor(3) as pool:
            results = list(pool.map(lambda _: self.tasks.submit(body, "retry_001"), range(3)))
            call.assert_called_once()
        self.assertEqual(results, [results[0]] * 3)
        self.assertEqual(results[0]["dispatch"], "unknown")
        self.assertNotIn("private-input", json.dumps(self.g.store.rows("task")))
        self.assertFalse({"encryptedSpec", "submissionHash"} & results[0].keys())
        with self.assertRaisesRegex(GatewayError, "idempotency_conflict"):
            self.tasks.submit(dict(body, argv=["another"]), "retry_001")
        self.g.file.assert_called_once()

    def test_external_task_is_readonly_and_notifies_once(self):
        body = {"workspaceId": "w_1", "statusPath": "out/status.json"}
        probe = {"path": "/data/project/out/status.json", "git": None}
        self.g.workspaces.probe = Mock(return_value=probe)
        state = dict(status="succeeded", verificationEvidence="producer_reported", private="hidden")
        self.g.execute.return_value = dict(outcome="SUCCEEDED", result=dict(truncated=False, stdout=json.dumps(state)))
        with patch("instabox_gateway.tasks.desktop_notify", return_value="submitted") as notify:
            row = self.tasks.watch(body, "watch_001")
            self.assertEqual(row, self.tasks.watch(body, "watch_001"))
            self.assertEqual(row, self.tasks.refresh(row["id"]))
            notify.assert_called_once()
        self.assertEqual(row["verificationEvidence"], "producer_reported")
        self.assertNotIn("private", row)
        for action in ("cancel", "verify", "resume"):
            with self.assertRaisesRegex(GatewayError, "external_task_readonly"):
                self.tasks.control(row["id"], action)
        self.g.execute.assert_called_once()
        self.g.file.assert_not_called()

    def test_probe_and_listing_preserve_distinct_error_status(self):
        workspace = self.g.workspaces.get("w_1")
        for output, status in (("no JSON", 502), ('{"runnerError":"private"}', 409)):
            self.g.execute.return_value = dict(outcome="NONZERO", result=dict(truncated=False, stdout=output))
            with self.assertRaisesRegex(GatewayError, "workspace_probe_failed") as error:
                self.g.workspaces.probe(workspace)
            self.assertEqual(error.exception.status, status)
            with self.assertRaisesRegex(GatewayError, "workspace_listing_failed") as error:
                self.g.workspaces._list_files("b_1", "/data", ".", "/data", 0)
            self.assertEqual(error.exception.status, 502)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Guest runner requires Linux")
    def test_local_guest_launch_verify_and_cancel(self):
        root = self.g.store.directory / "project"
        root.mkdir()
        self.g.settings.return_value = {"fileRoot": str(root.parent)}
        self.g.store.put("workspace", "w_1", dict(id="w_1", bindingId="b_1", remoteRoot=str(root)))

        def execute(payload):
            self.assertEqual(payload["target"], {"bindingId": "b_1"})
            argv = [sys.executable, *payload["argv"][1:]]
            proc = subprocess.run(argv, input=payload.get("stdin"), cwd=root, timeout=10,
                                  capture_output=True, text=True, check=True)
            return dict(outcome="SUCCEEDED", result=dict(truncated=False, stdout=proc.stdout, exitCode=0))

        def upload(target, name, data):
            self.assertEqual(Path(name).parent.resolve(), root / ".igw")
            Path(name).write_bytes(data)

        self.g.execute.side_effect = execute
        self.g.file.side_effect = upload
        with patch("instabox_gateway.tasks.desktop_notify", return_value="submitted"):
            for status, cmd in (("succeeded", "print('job')"), ("cancelled", "import time; time.sleep(5)")):
                body = dict(workspaceId="w_1", argv=["python3", "-c", cmd],
                            verifyArgv=["python3", "-c", "print('verified')"])
                self.g.execute.reset_mock()
                row = self.tasks.submit(body, status)
                self.assertEqual(row["dispatch"], "confirmed")
                self.assertEqual(self.g.execute.call_count, 3)  # Probe, prepare runner, start.
                if status == "cancelled":
                    row = self.tasks.control(row["id"], "cancel")
                deadline = time.monotonic() + 10
                while row["status"] in ("pending", "running") and time.monotonic() < deadline:
                    time.sleep(.05)
                    row = self.tasks.refresh(row["id"])
                self.assertEqual(row["status"], status, row)
                if status == "succeeded":
                    self.assertEqual(row["verification"], "verified")
                    logs = self.tasks.call(self.tasks.get(row["id"]), "logs")
                    self.assertEqual(logs["text"], "job\nverified\n")


@unittest.skipUnless(sys.platform.startswith("linux"), "Guest runner requires Linux")
class RunnerTests(unittest.TestCase):
    def setUp(self):
        from instabox_gateway.remote_runner import main
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve() / "project"
        self.task = self.root / ".igw" / "t_1"
        self.task.mkdir(parents=True)
        self.guest = main

    def run_guest(self, action, **args):
        return self.guest(action, dict(root=str(self.root), fileRoot=str(self.root.parent), taskId="t_1", **args))

    def test_log_offsets_count_bytes_and_both_sources_stay_inside_workspace(self):
        log = self.task / "stdout.log"
        log.write_bytes("测".encode() + b"x" * 65540)
        for action in ("logs", "watch-logs"):
            args = {"stdoutPath": ".igw/t_1/stdout.log"}
            first = self.run_guest(action, **args)
            self.assertEqual(first["offset"], 65536)
            self.assertEqual(first["text"], "测" + "x" * 65533)
            self.assertEqual(self.run_guest(action, offset=first["offset"], **args)["text"], "x" * 7)
        log.unlink()
        self.assertEqual(self.run_guest("logs", offset=5), {"channel": "stdout", "offset": 5, "text": ""})
        with self.assertRaises(FileNotFoundError):
            self.run_guest("watch-logs", **args)
        log.symlink_to(self.root.parent / "outside")
        for action in ("logs", "watch-logs"):
            with self.assertRaisesRegex(ValueError, "workspace_path_denied"):
                self.run_guest(action, **args)

    def test_runner_upload_never_follows_an_existing_link(self):
        runner = self.root / ".igw" / "runner.py"
        runner.symlink_to(self.root / "other.py")
        with self.assertRaisesRegex(ValueError, "workspace_path_denied"):
            self.run_guest("probe", path=str(runner), prepareRunner=True)

    def test_lost_worker_is_blocked_and_cannot_be_restarted_by_duplicate_start(self):
        path = self.task / "state.json"
        path.write_text(json.dumps({"status": "running", "pid": 1, "identity": "stale"}))
        blocked = self.run_guest("status")
        self.assertEqual(blocked, {"status": "blocked", "pid": 1, "identity": "stale",
                                   "error": "worker_missing_reconcile_required"})
        self.assertEqual(self.run_guest("start"), blocked)
        self.assertFalse((self.task / "spec.json").exists())
