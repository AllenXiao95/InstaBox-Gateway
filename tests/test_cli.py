import contextlib
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from instabox_gateway import cli, client
from instabox_gateway.auth import private_json
from instabox_gateway.errors import GatewayError
from instabox_gateway.store import Store


class CliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name)
        self.base = ["--data-dir", temp.name]
        self.stdout, self.stderr = io.StringIO(), io.StringIO()
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        for context in (contextlib.redirect_stdout(self.stdout), contextlib.redirect_stderr(self.stderr),
                        patch.dict(os.environ, IGW_TOKEN="test-only", IGW_URL="http://127.0.0.1:18761")):
            stack.enter_context(context)
        self.open = stack.enter_context(patch("urllib.request.build_opener")).return_value.open

    def test_up_creates_store_without_exposing_credentials_and_reuses_running_instance(self):
        password = "new-private-passphrase"
        record = {"port": 18799, "pid": 123, "instanceId": "a" * 32}
        def request(directory, action):
            return record, record if action == "status" else {"ticket": "single-use"}
        with patch.object(cli.getpass, "getpass", side_effect=[password, password]) as prompt, \
                patch.object(cli, "launch_background", return_value=record) as launch, \
                patch.object(cli, "local_request", side_effect=request), patch.object(cli.webbrowser, "open") as browser:
            self.assertEqual(cli.main(self.base + ["up", "--port", "18799"]), 0)
            private_json(self.path / "server.json", record)
            private_json(self.path / "local-access.json", record)
            with patch.object(cli, "ProcessLock", side_effect=GatewayError("server_already_running")):
                self.assertEqual(cli.main(self.base + ["up"]), 0)
                self.assertEqual(cli.main(self.base + ["up", "--no-open"]), 0)
                self.assertEqual(cli.main(self.base + ["up", "--port", "18798"]), 1)
            self.assertEqual(browser.call_count, 2)
            browser.assert_called_with("http://127.0.0.1:18799/#login=single-use")
            launch.assert_called_once_with(self.path.resolve(), password, 18799)
            self.assertEqual(prompt.call_count, 2)
        with contextlib.closing(Store(self.path, password)) as store:
            for secret in (password, "single-use", store.token("admin"), store.token("execution")):
                self.assertNotIn(secret, self.stdout.getvalue() + self.stderr.getvalue())

    def test_up_rejects_bad_port_and_mismatched_passphrases_before_creation(self):
        with patch.object(cli.getpass, "getpass", side_effect=["long passphrase", "different"]), \
                patch.object(cli, "launch_background") as launch:
            self.assertEqual(cli.main(self.base + ["up", "--port", "0"]), 1)
            self.assertEqual(cli.main(self.base + ["up"]), 1)
            launch.assert_not_called()
        self.assertFalse((self.path / "gateway.sqlite3").exists())

    def invoke(self, argv, *replies):
        self.open.reset_mock()
        self.open.side_effect = [io.BytesIO(json.dumps(reply).encode()) for reply in replies]
        return client.main(self.base + argv)

    def test_machine_specs_are_opt_in(self):
        for argv, path in [(["machines"], "machines"), (["machines", "--specs"], "machines?specs=1"),
                           (["--account", "a_x", "machines", "--specs"], "machines?accountId=a_x&specs=1"),
                           (["--account", "a_x", "specs"], "specs?accountId=a_x")]:
            self.assertEqual(self.invoke(argv, {}), 0)
            self.assertEqual(self.open.call_args.args[0].selector, "/api/v1/" + path)
        with self.assertRaises(SystemExit):
            self.invoke(["specs"])
        self.open.assert_not_called()

    def test_run_resolves_unique_name_without_overwriting_default_workspace(self):
        profile = {"workspaceId": "w_test"}
        private_json(self.path / "client.json", profile)
        rows = [self.account("a_one", "lab"), self.account("a_two", "other")]
        for name in ("lab/build", "lab/m_test", "a_one/build", "a_one/m_test", "build"):
            inventory = {"accounts": rows if "/" in name else rows[:1]}
            argv = ["run", "--cwd", "/data", "--timeout", "20", name, "--", "echo", "a b", "--"]
            self.assertEqual(self.invoke(argv, inventory, {"result": {"exitCode": 17}}), 17)
            first, second = [call.args[0] for call in self.open.call_args_list]
            self.assertEqual((first.selector, second.selector), ("/api/v1/machines", "/api/v1/exec"))
            self.assertEqual(json.loads(second.data), {"target": {"accountId": "a_one", "machineId": "m_test"},
                                                       "argv": ["echo", "a b", "--"], "cwd": "/data", "timeoutSeconds": 20})
        self.assertEqual(json.loads((self.path / "client.json").read_text()), profile)

    def test_extended_timeout_is_opt_in_and_never_changes_exec(self):
        for timeout, endpoint in [(120, "exec"), (121, "commands"), (600, "commands")]:
            args = ["run", "--timeout", str(timeout), "build", "--", "pwd"]
            self.assertEqual(self.invoke(args, {"accounts": [self.account("a_one", "lab")]}, {}), 0)
            call = self.open.call_args
            self.assertEqual(call.args[0].selector, "/api/v1/" + endpoint)
            self.assertGreater(call.kwargs["timeout"], timeout)
        self.assertEqual(self.invoke(["--binding", "b_x", "exec", "--timeout", "121", "--", "pwd"], {}), 0)
        self.assertEqual(self.open.call_args.args[0].selector, "/api/v1/exec")
        with self.assertRaises(SystemExit):
            self.invoke(["run", "--timeout", "601", "build", "--", "pwd"])
        self.open.assert_not_called()

    @staticmethod
    def account(account_id, alias, **changes):
        machine = {"id": "m_test", "name": "build", "protected": False, "state": "running", **changes}
        return {"accountId": account_id, "alias": alias, "machines": [machine], "complete": True, "cached": False}

    def test_unsafe_or_ambiguous_run_never_dispatches(self):
        row = self.account("a_one", "lab")
        for name, rows in [("lab/build", [row, self.account("a_two", "lab")]),
                           ("build", [row, self.account("a_two", "other", state="suspended")]),
                           ("build", [{**row, "complete": False}]), ("build", [{**row, "cached": True}]),
                           ("build", [self.account("a_one", "lab", protected=True)]),
                           ("build", [self.account("a_one", "lab", state="suspended")]), ("buil", [row])]:
            with self.subTest(name=name, rows=rows):
                self.assertEqual(self.invoke(["run", name, "--", "pwd"], {"accounts": rows}), 1)
                self.assertEqual(self.open.call_count, 1)
                self.assertEqual(self.open.call_args.args[0].get_method(), "GET")
        for argv in (["run", "build"], ["run", "--timeout", "0", "build", "--", "pwd"],
                     ["--workspace", "w_test", "run", "build", "--", "pwd"]):
            with self.assertRaises(SystemExit):
                self.invoke(argv)
            self.open.assert_not_called()

    def test_run_preserves_utf8_and_exit_code_through_windows_pipes(self):
        inventory = {"accounts": [self.account("a_one", "lab")]}
        response = {"result": dict(exitCode=7, stdout="已完成\n", stderr="警告\n")}
        with io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as out, \
                io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="backslashreplace") as err:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = self.invoke(["run", "build", "--", "pwd"], inventory, response)
            self.assertEqual(code, 7)
            for stream, channel in ((out, "stdout"), (err, "stderr")):
                stream.flush()
                self.assertEqual(stream.buffer.getvalue(), response["result"][channel].encode("utf-8"))

    def test_gpu_filters_and_run_output(self):
        self.assertEqual(self.invoke(["resources", "--gpu", "l4:2"], {}), 0)
        self.assertEqual(self.open.call_args.args[0].selector, "/api/v1/scheduler/resources?gpu=l4%3A2")
        for argv in (["schedule", "--gpu", "a100"], ["schedule-exec", "--gpu", "a100", "--", "pwd"]):
            self.assertEqual(self.invoke(argv, {}), 0)
            self.assertEqual(json.loads(self.open.call_args.args[0].data)["gpu"], "a100")
        inventory = {"accounts": [self.account("a_one", "lab")]}
        response = {"result": dict(exitCode=2, stdout="remote out", stderr="remote err")}
        self.assertEqual(self.invoke(["run", "build", "--", "pwd"], inventory, response), 2)
        self.assertTrue(self.stdout.getvalue().endswith("remote out"))
        self.assertEqual(self.stderr.getvalue(), "remote err")
        self.assertEqual(self.invoke(["run", "--json", "build", "--", "pwd"], inventory, response), 2)
        self.assertTrue(self.stdout.getvalue().endswith(json.dumps(response) + "\n"))
