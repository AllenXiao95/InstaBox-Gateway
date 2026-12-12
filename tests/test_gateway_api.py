"""Exercise real HTTP parsing, authorization and dispatch on loopback, with no cloud credentials."""
import hashlib
import http.client
import io
import json
import os
import tempfile
import threading
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from instabox_gateway.errors import GatewayError
from instabox_gateway.gateway import Gateway
from instabox_gateway.http import Server
from instabox_gateway.store import Store


class GatewayAPI(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(temp.name, "offline-fixture", create=True)
        self.addCleanup(self.store.close)
        with patch.dict(os.environ, IGW_GOOGLE_OAUTH_CLIENT_FILE="", IGW_UPSTREAM_PROXY=""):
            gateway = Gateway(self.store, self)
        server = Server(("127.0.0.1", 0), gateway)
        self.addCleanup(server.server_close)
        self.address = server.server_address
        thread = threading.Thread(target=server.serve_forever, args=(.01,), daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.shutdown)
        self.spec = dict(vcpus=8, memMiB=16384, gpuType="l4", gpus=2)
        self.machine = dict(id="m_gpu", name="Train", state="running", orgId="org")
        self.me = dict(userId=9, orgId="org", org=dict(tier="pro", name="private"),
                       allowedSpecs=[dict(self.spec, metadata="private")], idleChoicesSeconds=[300, 600],
                       csrfToken="private")
        self.offline = False
        self.calls = []
        account = self.api("/admin/accounts", "POST", dict(alias="test", apiKey="ibk_private"), 201, "admin")
        self.target = dict(accountId=account["id"], machineId=self.machine["id"])
        self.query = "accountId=" + account["id"]
        self.calls.clear()

    def request(self, key, method, path, **options):
        """Only substitute the upstream transport. Exercise the actual encrypted store and router."""
        self.assertEqual(key, "ibk_private")
        self.calls.append((method, path, options))
        if self.offline:
            raise GatewayError("upstream_network_error", 502)
        machine = dict(self.machine, spec=dict(self.spec, metadata="private"), env={"TOKEN": "private"},
                       runtime=dict(ready=True, token="private"), template=dict(id="gpu", url="private"))
        if path == "/v1/usage":
            return 200, dict(cost=dict(costUSD="0.4500", creditsUSD=0, remainingUSD=2, invoice="private"))
        if path == "/v1/usage/machines":
            return 200, dict(machines=[dict(id="m_gpu", computeUSD="1.53", metadata="private")], total=1)
        if path == "/v1/me":
            return 200, self.me
        if path == "/v1/machines":
            return 200, dict(machines=[machine], nextCursor=None)
        if path == "/v1/machines/m_gpu":
            return 200, machine
        if path.endswith("/connection-info"):
            raise GatewayError("missing_scope", 403)
        if path.endswith("/exec"):
            return 200, dict(exitCode=7, timedOut=False, truncated=False, stdout="ok", stderr="err", raw="private")
        if path.endswith("/files") and method == "PUT":
            self.data = b"".join(iter(options["body"].read, b""))
            return 201, dict(created=True, size=len(self.data), sha256=hashlib.sha256(self.data).hexdigest())
        if path.endswith("/files/content") and options.get("stream"):
            reader = io.BytesIO(self.data)
            reader.headers = {"Content-Length": str(len(self.data))}
            return 200, reader
        if path.endswith("/resume") or path == "/v1/operations/op_resume":
            state = "succeeded" if method == "GET" else "queued"
            return 200 if method == "GET" else 202, dict(type="resume", id="op_resume", machineId="m_gpu", state=state)
        if path.endswith("/stop"):
            return 202, dict(type="stop", id="op_stop", machineId="m_gpu", state="queued")
        self.fail(f"Unexpected upstream call: {method} {path}")

    def api(self, path, method="GET", data=None, status=200, role="execution", **headers):
        if role:
            headers["Authorization"] = "Bearer " + self.store.token(role)
        if isinstance(data, bytes):
            headers["Content-Type"] = "application/octet-stream"
        elif data is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(data)
        conn = http.client.HTTPConnection(*self.address, timeout=5)
        try:
            conn.request(method, "/api" + path, data, headers)
            response = conn.getresponse()
            self.headers = response.headers
            raw = response.read()
            self.assertEqual(response.status, status, raw[:250])
            self.assertEqual(self.headers["Cache-Control"], "no-store")
            if self.headers.get_content_type() == "application/octet-stream":
                return raw
            self.assertNotIn(b"private", raw)
            return json.loads(raw)
        finally:
            conn.close()

    def test_inventory_and_detail_are_opt_in_even_on_cache_fallback(self):
        legacy = dict(self.machine, protected=False)
        expanded = dict(legacy, spec=self.spec, template={"id": "gpu"}, runtime={"ready": True})
        for offline in (False, True):
            self.offline = offline
            for suffix, expected in (("&specs=1", expanded), ("", legacy)):
                with self.subTest(offline=offline, suffix=suffix):
                    row, = self.api("/v1/machines?" + self.query + suffix)["accounts"]
                    self.assertEqual((row["complete"], row["cached"]), (not offline, offline))
                    self.assertEqual(row["machines"], [expected])
                    if not offline:
                        detail = self.api("/v1/machine?" + urlencode(self.target) + suffix)
                        self.assertEqual(detail, dict(expected, accountId=self.target["accountId"]))
        self.assertNotIn("private", json.dumps(self.store.rows("cache")))

    def test_usage_is_admin_only_and_never_persisted(self):
        account = "/admin/usage?" + self.query
        machines = "/admin/usage/machines?" + self.query + "&limit=20&offset=0"
        for path in (account, machines):
            self.api(path, status=401)
            self.api(path, status=401, role=None)
        self.assertFalse(self.calls)
        bill = self.api(account, role="admin")["cost"]
        self.assertEqual((bill["costUSD"], bill["creditsUSD"], bill["remainingUSD"]), ("0.4500", 0, 2))
        page = self.api(machines, role="admin")
        self.assertEqual(page["machines"], [dict(id="m_gpu", computeUSD="1.53")])
        self.assertNotIn("costUSD", json.dumps(self.store.rows("cache")))
        self.assertEqual([c[0] for c in self.calls], ["GET", "GET"])

    def test_account_specs_are_scoped_and_redacted(self):
        path = "/v1/specs?" + self.query
        self.assertEqual(self.api(path), dict(accountId=self.target["accountId"], allowedSpecs=[self.spec],
                                              idleChoicesSeconds=[300, 600], org={"tier": "pro"}))
        self.me["orgId"] = "other"
        self.assertEqual(self.api(path, status=409)["error"]["code"], "identity_mismatch")
        for invalid in ("/v1/specs", path + "&" + self.query, "/v1/machines?specs=yes"):
            self.assertEqual(self.api(invalid, status=400)["error"]["code"], "invalid_request")

    def test_binding_exec_and_extended_timeout(self):
        selected = self.api("/v1/bindings", "POST", {"target": self.target}, 201)
        self.assertNotIn("spec", selected["machine"])
        self.assertEqual(selected["ssh"]["status"], "unavailable")
        target = {"bindingId": selected["binding"]["id"]}
        for route, maximum in (("exec", 120), ("commands", 600)):
            path = "/v1/" + route
            body = dict(target=target, argv=["echo", "a b"], timeoutSeconds=maximum)
            reply = self.api(path, "POST", body)
            self.assertEqual(reply["outcome"], "NONZERO")
            self.assertEqual(reply["result"], dict(exitCode=7, stdout="ok", stderr="err", timedOut=False, truncated=False))
            self.assertEqual(self.calls[-1], ("POST", "/v1/machines/m_gpu/exec",
                             dict(body=dict(argv=body["argv"], timeoutSeconds=maximum), timeout=maximum + 15)))
            self.calls.clear()
            for bad in (True, 0, maximum + 1):
                self.api(path, "POST", dict(body, timeoutSeconds=bad), 400)
            self.assertFalse(self.calls)
        self.api("/admin/protections", "PUT", dict(machineId="m_gpu", protected=True), 200, "admin")
        self.assertEqual(self.api(path, "POST", body, 403)["error"]["code"], "machine_protected")
        self.assertFalse(self.calls)

    def test_admin_boundary_and_cookie_csrf_on_compute(self):
        path = "/admin/compute/stop"
        body = dict(self.target, confirm=True)
        self.api("/v1/machines", role=None, status=401)
        self.api("/admin/compute/templates?" + self.query, status=401)
        self.api(path, "POST", body, 401)
        origin = "http://%s:%i" % self.address
        session = self.api("/auth/login", "POST", {}, 200, "admin", Origin=origin)
        headers = {"Idempotency-Key": "intent-123", "Origin": origin, "Cookie": self.headers["Set-Cookie"].split(";")[0]}
        self.assertEqual(self.api(path, "POST", body, 403, None, **headers)["error"]["code"], "csrf_required")
        self.assertFalse(self.calls)
        headers["X-Gateway-CSRF"] = session["csrf"]
        for _ in range(2):
            self.assertEqual(self.api(path, "POST", body, 202, None, **headers)["id"], "op_stop")
        self.assertEqual([path for method, path, _ in self.calls if method == "POST"], ["/v1/machines/m_gpu/stop"])

    def test_binary_roundtrip_header_and_path_contract(self):
        path = "/v1/file?" + urlencode(dict(self.target, path="/data/home/igw-workspaces/hello.bin"))
        for data in (b"", bytes(range(256)) * 257):
            uploaded = self.api(path, "PUT", data, 201)
            self.assertEqual(uploaded, dict(size=len(data), created=True, sha256=hashlib.sha256(data).hexdigest()))
            self.assertEqual(self.api(path + "&download=1"), data)
            self.assertEqual(self.headers["Content-Disposition"], "attachment; filename*=UTF-8''hello.bin")
            self.assertTrue(self.headers["X-Gateway-Request-Id"].startswith("r_"))
        self.calls.clear()
        self.assertEqual(self.api(path, status=400, Range="bytes=0-1")["error"]["code"], "range_not_supported")
        self.assertEqual(self.api(path + "/../escape", status=403)["error"]["code"], "file_path_denied")
        self.assertFalse(self.calls)

    def test_resume_requires_policy_and_replays_only_the_local_receipt(self):
        self.machine["state"] = "suspended"
        path, headers = "/v1/resumes", {"Idempotency-Key": "intent-resume"}
        body = dict(target=self.target, allowWake=True)
        self.api(path, "POST", body, 403, **headers)
        self.api("/admin/settings", "PATCH", {"allowResume": True}, 200, "admin")
        self.api(path, "POST", dict(body, allowWake=False), 403, **headers)
        self.assertFalse(self.calls)
        receipt = self.api(path, "POST", body, 202, **headers)
        self.assertEqual(receipt["state"], "queued")
        self.assertEqual(self.api(path, "POST", body, 202, **headers), receipt)
        checked = self.api(path + "/intent-resume")
        self.assertEqual(checked["state"], "succeeded")
        self.assertEqual(self.api(path, "POST", body, 202, **headers), checked)
        self.assertEqual([opts["body"] for method, _, opts in self.calls if method == "POST"], [{"vault": False}])

    def test_gpu_scheduler_only_probes_matching_and_ready_devices(self):
        path = "/v1/scheduler"
        with patch("instabox_gateway.scheduler.Scheduler._probe") as probe:
            for gpu in ("a100", "l4:4"):
                self.assertEqual(self.api(path + "/resources?gpu=" + gpu)["resources"], [])
            probe.assert_not_called()
            probe.return_value = {"idle": True, "reason": "idle", "metrics": {"gpuBusy": None, "cpuPercent": 1}}
            row, = self.api(path + "/resources?gpu=l4:2")["resources"]
            self.assertEqual(row["reason"], "gpu_probe_unavailable")
            self.api(path + "/allocate", "POST", {"gpu": "l4"}, 409)
            probe.return_value["metrics"]["gpuBusy"] = False
            result = self.api(path + "/exec", "POST", {"gpu": "l4:2", "cmd": "pwd"})
            self.assertEqual(result["machineId"], "m_gpu")
            self.assertTrue(result["scheduling"]["leaseReleased"])
            self.assertEqual(row["spec"], self.spec)

    def test_gpu_rejects_bad_filter_before_inventory(self):
        for gpu in (False, 2, "l4:0", "l4:3", "l4:20", "l4:", "", "abc/other", None):
            self.api("/v1/scheduler/exec", "POST", {"gpu": gpu, "cmd": "pwd"}, 400)
        self.assertFalse(self.calls)
        self.assertFalse(self.store.rows("scheduler_lease"))
