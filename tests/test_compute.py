"""Cloud management contract tests using real encrypted storage and a fake transport."""
import json
import http.client
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import Mock

from instabox_gateway.errors import GatewayError
from instabox_gateway.gateway import Gateway
from instabox_gateway.http import Server
from instabox_gateway.store import Store


class ComputeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = Store(directory.name, "synthetic passphrase", create=True)
        self.addCleanup(store.close)
        self.machine = dict(id="m_box", orgId="org", state="running", spec={"vcpus": 4},
                            template={"id": "agent-browser"}, metadata={"password": "omit"})
        self.op = dict(id="op_42", machineId="m_box", type="create", state="queued")
        transport = Mock()
        transport.request.side_effect = [(200, {"userId": 13, "orgId": "org"}),
                                         (200, {"machines": [], "nextCursor": None})]
        self.g = Gateway(store, transport)
        self.aid = self.g.save_account(dict(alias="test", apiKey="ibk_test"))["id"]
        self.compute = self.g.compute
        self.calls = []
        self.answer = (202, self.op)

        def dispatch(key, method, path, **kw):
            self.calls.append((method, path, kw))
            if method == "GET" and path == "/v1/machines/m_box":
                return 200, self.machine
            if isinstance(self.answer, Exception):
                raise self.answer
            return self.answer

        transport.request.side_effect = dispatch

    def write(self, action, options=None, key="submit-1", **overrides):
        body = dict(accountId=self.aid, confirm=True, options=options or {})
        if action != "create":
            body["machineId"] = "m_box"
        return self.compute.write(action, {**body, **overrides}, key)

    def read(self, action, **q):
        return self.compute.read(action, dict(accountId=self.aid, **q))

    def test_gpu_create_and_terminal_operation_do_not_disclose_secrets(self):
        options = dict(name="Train-2", gpu="l4:2", queue={"maxWaitSeconds": 14400})
        self.assertEqual(self.write("create", options), self.op)
        method, path, request = self.calls[-1]
        self.assertEqual((method, path), ("POST", "/v1/machines"))
        self.assertEqual(request["body"], dict(options, vault=False, secrets=[]))
        self.assertNotEqual(request["idempotency"], "submit-1")
        self.assertEqual(self.g.requests()[0]["outcome"], "PENDING")
        self.answer = (200, dict(self.op, state="succeeded", machine=self.machine, token="omit"))
        result = self.read("operation", operationId="op_42")
        self.assertNotIn("omit", json.dumps(result))
        self.assertEqual(result["machine"]["spec"], {"vcpus": 4})
        self.assertEqual(self.g.requests()[0]["outcome"], "SUCCEEDED")

    def test_admin_http_routes_require_management_credential(self):
        with Server(("127.0.0.1", 0), self.g) as server:
            body = dict(accountId=self.aid, confirm=True, options={"gpu": "l4"})
            for role, status in (("execution", 401), ("admin", 202)):
                worker = threading.Thread(target=server.handle_request, daemon=True)
                worker.start()
                client = http.client.HTTPConnection(*server.server_address, timeout=5)
                try:
                    client.request("POST", "/api/admin/compute/create", json.dumps(body),
                                   {"Content-Type": "application/json", "Idempotency-Key": "http-call",
                                    "Authorization": "Bearer " + self.g.store.token(role)})
                    response = client.getresponse()
                    self.assertEqual(response.status, status)
                    self.assertNotIn(b"ibk_", response.read())
                finally:
                    client.close()
                    worker.join(timeout=5)
        self.assertEqual(len(self.calls), 1)

    def test_protection_added_between_preflight_and_dispatch_is_honored(self):
        prepare = self.compute._prepare

        def protect(*args):
            plan = prepare(*args)
            self.g.protect("m_box", True)
            return plan

        self.compute._prepare = protect
        with self.assertRaisesRegex(GatewayError, "machine_protected"):
            self.write("stop")
        self.assertEqual([method for method, *_ in self.calls], ["GET"])
        self.assertFalse(self.g.requests())

    def test_bad_inputs_do_not_contact_upstream(self):
        for options in [{"gpu": "l4:3"}, {"gpu": "l4", "vcpus": 2, "memMiB": 4096},
                        {"templateId": "macos"}, {"gpu": "l4", "queue": {"maxWaitSeconds": 86401}},
                        {"queue": {}, "failFast": True}, {"gpu": "l4", "queue": {"maxWaitSeconds": True}},
                        {"autoSuspendAfterSeconds": -1}, {"snapshotId": "sn_1", "templateId": "gpu"},
                        {"env": {}}, {"metadata": {}}, {"orgId": "other"}, {"vault": True},
                        {"templateId": "../foo"}, {"secrets": "all"}, {"gpu": "t4", "queue": {"url": "omit"}}]:
            with self.subTest(options=options), self.assertRaises(GatewayError):
                self.write("create", options)
        for overrides in [{"confirm": 1}, {"confirm": False}, {"machineId": "m_box"}, {"key": "short"}]:
            with self.assertRaises(GatewayError):
                self.write("create", **overrides)
        self.assertFalse(self.calls)
        self.assertFalse(self.g.requests())

    def test_inventory_and_catalog_keep_legacy_shape_and_filter_nested_secrets(self):
        self.answer = (200, {"machines": [self.machine], "nextCursor": None})
        machine = self.g.inventory()["accounts"][0]["machines"][0]
        self.assertEqual(set(machine), {"id", "orgId", "state", "protected"})
        gpu = dict(type="a100", counts=[1, 2, 4, True], sizes=[{"vcpus": 8, "secret": "omit"}])
        self.answer = (200, {"templates": [dict(id="gpu", gpuTypes=[gpu], imageUrl="omit")]})
        catalog = self.read("templates")
        self.assertNotIn("omit", json.dumps(catalog))
        self.assertEqual(catalog["gpuTypes"][0]["counts"], [1, 2, 4])
        self.answer = (200, {"entries": [{"machineId": "m_box", "url": "omit"}], "nextCursor": "next"})
        self.assertEqual(self.read("queue", state="all"), {"queue": [{"machineId": "m_box"}], "nextCursor": "next"})

    def test_configure_live_and_fixed_sizes(self):
        options = dict(vcpus=8, memMiB=16384, apply="live")
        self.answer = (202, dict(self.op, type="resize"))
        self.write("configure", options)
        self.assertEqual(self.calls[-1][:2], ("PATCH", "/v1/machines/m_box"))
        self.assertEqual(self.calls[-1][2]["body"], options)
        self.answer = (200, self.machine)
        self.assertNotIn("metadata", self.write("configure", {"autoSuspendAfterSeconds": 0}, key="submit-2"))
        self.machine["spec"] = dict(gpuType="h100", gpus=1)
        for action, opts in [("configure", options), ("suspend", {}), ("fork", {}), ("snapshot", {"name": "run"})]:
            with self.assertRaises(GatewayError):
                self.write(action, opts, key="submit-3")
        self.assertEqual(sum(m != "GET" for m, *_ in self.calls), 2)

    def test_network_policy_is_restricted_to_linux_and_valid_destinations(self):
        policy = dict(outbound="restricted", allowDomains=["*.example.org"], allowCidrs=["1.1.1.1"])
        self.write("create", {"networkPolicy": policy})
        self.assertEqual(self.calls[-1][2]["body"]["networkPolicy"], policy)
        for update in [dict(allowDomains=["*"]), dict(allowDomains=["https://example.org"]),
                       dict(allowCidrs=["127.0.0.1"]), dict(allowCidrs=["0.0.0.0/0"]),
                       dict(allowDomains=["localhost"] * 101), dict(outbound="open"), dict(secret=1)]:
            with self.subTest(update=update), self.assertRaises(GatewayError):
                self.write("create", {"networkPolicy": {**policy, **update}}, key="submit-2")
        with self.assertRaises(GatewayError):
            self.write("create", {"gpu": "l4", "networkPolicy": policy}, key="submit-2")
        self.assertEqual(len(self.calls), 1)

    def test_resume_cannot_be_bypassed_and_protected_machine_never_contacted(self):
        self.machine["state"] = "suspended"
        with self.assertRaises(GatewayError):
            self.write("start")
        self.g.protect("m_box", True)
        for action in ("start", "stop", "suspend", "fork"):
            with self.assertRaisesRegex(GatewayError, "machine_protected"):
                self.write(action)
        self.assertEqual(len(self.calls), 1)
        self.assertFalse(self.g.requests())

    def test_mac_requires_lease_and_cancel_is_pinned_to_live_queue_entry(self):
        self.machine.update(state="stopped", template={"id": "macos"})
        self.op["type"] = "start"
        with self.assertRaisesRegex(GatewayError, "minimum_lease_required"):
            self.write("start")
        self.write("start", dict(acceptMinimumLease=True, queue=dict(autoLease=True, maxWaitSeconds=604800)))
        self.machine.update(queue={"id": "mq_live"})
        with self.assertRaisesRegex(GatewayError, "queue_mismatch"):
            self.write("cancel", dict(queueId="mq_other"), key="submit-2")
        self.answer = (204, {})
        self.write("cancel", dict(queueId="mq_live"), key="submit-2")
        self.assertEqual(self.calls[-1][:2], ("DELETE", "/v1/mac-queue/mq_live"))

    def test_snapshot_and_fork(self):
        snap = dict(id="sn_one", status="ready", sourceMachineId="m_box", description="omit")
        self.answer = (201, snap)
        self.assertEqual(self.write("snapshot", {"name": "start"})["state"], "ready")
        self.assertEqual(self.calls[-1][:2], ("POST", "/v1/machines/m_box/snapshots"))
        self.answer = (200, {"snapshots": [snap]})
        self.assertNotIn("omit", json.dumps(self.read("snapshots")))
        self.answer = (202, dict(self.op, machineId="m_new"))
        self.assertEqual(self.write("fork", {"name": "dev2"}, key="submit-2")["machineId"], "m_new")
        self.assertEqual(self.calls[-1][:2], ("POST", "/v1/machines/m_box/fork"))

    def test_replay_does_not_duplicate_mutations_even_when_transport_fails(self):
        self.answer = GatewayError("upstream_network_error", 502, outcome="UNKNOWN")
        for _ in range(2):
            with self.assertRaises(GatewayError) as error:
                self.write("create")
            self.assertEqual(error.exception.outcome, "UNKNOWN")
        with self.assertRaisesRegex(GatewayError, "idempotency_conflict"):
            self.write("create", {"name": "other"})
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.g.requests()[0]["outcome"], "UNKNOWN")

    def test_concurrent_replays_send_exactly_one_write(self):
        barrier = threading.Barrier(2)
        prepare = self.compute._prepare

        def concurrent(*args):
            result = prepare(*args)
            barrier.wait(timeout=5)
            return result

        self.compute._prepare = concurrent
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(self.write, "create") for _ in range(2)]
        for future in futures:
            try:
                self.assertEqual(future.result(), self.op)
            except GatewayError as error:
                self.assertEqual(error.code, "operation_unresolved")
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.write("create"), self.op)
