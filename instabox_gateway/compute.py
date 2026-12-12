"""Explicit, admin-only machine operations. No automatic retries or wakeups."""
import hashlib
import ipaddress
import json
import re

from .errors import GatewayError
from .gateway import MACHINE_PARTS, SPEC, fields, gpu_spec, identifier, public_fields, require, text
from .upstream import COMPUTE_CODES, SAFE_CODES

SIZING = "vcpus memMiB "
CONFIG = SIZING + "name autoSuspendAfterSeconds maxRunMinutes persistentDiskGiB rootDiskGiB networkPolicy "
ACTIONS = {
    "create": CONFIG + "templateId templateVersion snapshotId gpu queue failFast acceptMinimumLease",
    "configure": CONFIG + "apply cancelScheduled",
    "start": SIZING + "acceptMinimumLease rescue queue",
    "suspend": "", "stop": "", "cancel": "queueId",
    "snapshot": "name rootOnly", "fork": SIZING + "name acceptMinimumLease networkPolicy elsewhere",
}
READS = {"templates": "", "queue": "cursor state", "operation": "operationId",
         "snapshots": "cursor", "snapshot": "snapshotId"}
LIMITS = {"vcpus": (1, 32), "memMiB": (512, 131072), "maxRunMinutes": (-1, 2147483647),
          "autoSuspendAfterSeconds": (0, 86400), "persistentDiskGiB": (1, 1024), "rootDiskGiB": (1, 1024)}
QUEUE = MACHINE_PARTS["queue"] + " machineId createdAt endedAt"
TERMINAL = {"failed": "FAILED", "succeeded": "SUCCEEDED"}


def _network_policy(policy):
    fields(policy, ("outbound", "allowDomains", "allowCidrs"))
    domains, ranges = policy.get("allowDomains", []), policy.get("allowCidrs", [])
    require(isinstance(domains, list) and len(domains) <= 100 and isinstance(ranges, list) and len(ranges) <= 50)
    require(policy.get("outbound") == "restricted" or policy.get("outbound") == "open" and not (domains or ranges))
    for domain in domains:
        labels = text(domain, 253).removeprefix("*.").split(".")
        require(len(labels) >= 2 and not labels[-1].isdigit() and
                all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label) for label in labels))
    for value in ranges:
        try:
            network = ipaddress.ip_network(text(value, 64))
        except ValueError:
            raise GatewayError("invalid_network_range") from None
        require(network.prefixlen and network.is_global and not network.is_multicast, "invalid_network_range")


def _options(action, options):
    fields(options, ACTIONS[action].split())
    for k in options.keys() & LIMITS.keys():
        low, high = LIMITS[k]
        require(type(options[k]) is int and low <= options[k] <= high)
    for k in options.keys() & {"acceptMinimumLease", "rescue", "failFast", "rootOnly", "cancelScheduled"}:
        require(type(options[k]) is bool)
    if "name" in options or action == "snapshot":
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,62}", text(options.get("name"))))
    require(("vcpus" in options) == ("memMiB" in options))
    if "elsewhere" in options:
        require(options["elsewhere"] == "allow")
    if action == "configure":
        require(options)
        if "apply" in options:
            resize_disk = "persistentDiskGiB" in options or "rootDiskGiB" in options
            require(options["apply"] in ("live", "move", "restart") and
                    ("vcpus" in options or options["apply"] == "restart" and resize_disk))
    if "snapshotId" in options:
        identifier(options["snapshotId"], "sn_")
        require("templateId" not in options and "templateVersion" not in options)
    if "networkPolicy" in options:
        _network_policy(options["networkPolicy"])
    for k in options.keys() & {"templateId", "templateVersion"}:
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.@-]{0,127}", text(options[k])))
    if "gpu" in options:
        gpu_spec(options["gpu"])
        require("vcpus" not in options)
    if "queue" in options:
        queue = options["queue"]
        fields(queue, ("maxWaitSeconds", "autoLease"))
        seconds = queue.get("maxWaitSeconds", 3600)
        require("failFast" not in options and type(queue.get("autoLease", False)) is bool)
        require(type(seconds) is int and 60 <= seconds <= 604800)
    if action == "cancel":
        identifier(options.get("queueId"), "")


def _items(value):
    require(isinstance(value, list) and all(isinstance(x, dict) for x in value), "invalid_catalog", 502)
    return value


def _template(t):
    row = public_fields(t, "id name version os arch hidden creatable latest ownSize gpu gpuMode")
    row["defaultSpec"] = public_fields(t.get("defaultSpec"), SPEC)
    row["minimumLease"] = public_fields(t.get("minimumLease"), "hours hourUSD minimumUSD")
    row["sizes"] = [public_fields(s, SPEC) for s in _items(t.get("sizes") or [])]
    row["gpuTypes"] = []
    for item in _items(t.get("gpuTypes") or []):
        gpu = public_fields(item, "type model memGiB maxPerMachine default queued")
        counts = item.get("counts")
        if isinstance(counts, list):
            gpu["counts"] = [x for x in counts if type(x) is int and x > 0]
        gpu["sizes"] = [public_fields(s, SPEC) for s in _items(item.get("sizes") or [])]
        row["gpuTypes"].append(gpu)
    return row


def _snapshot(data):
    row = public_fields(data, "id name status state sourceMachineId orgId sizeLocked createdAt")
    require(re.fullmatch(r"sn_[A-Za-z0-9_-]+", str(row.get("id"))), "invalid_snapshot", 502)
    row["state"] = row.get("status", row.get("state"))
    row["template"] = public_fields(data.get("template"), "id version")
    row["spec"] = public_fields(data.get("spec"), SPEC)
    return row


class Compute:
    def __init__(self, gateway):
        self.g = gateway

    def read(self, action, q):
        require(action in READS, "route_not_found", 404)
        fields(q, ["accountId", *READS[action].split()])
        ctx = self.g.context(identifier(q.get("accountId"), "a_"))

        def get(path, **kwargs):
            _, data = self.g._call(ctx, "GET", "/v1/" + path, **kwargs)
            self.g._current(ctx)
            return data

        if action == "operation":
            ident = identifier(q.get("operationId"), "op_")
            data = get("operations/" + ident)
            require(data.get("id") == ident, "operation_mismatch", 502)
            result = self._operation(ctx, data)
            if result["state"] in TERMINAL:
                self._settle(ctx, result)
            return result
        if action == "snapshot":
            ident = identifier(q.get("snapshotId"), "sn_")
            row = _snapshot(get("snapshots/" + ident))
            require(row["id"] == ident, "snapshot_mismatch", 502)
            return row
        if action == "templates":
            rows = [_template(t) for t in _items(get("templates").get("templates"))]
            return {"templates": rows, "gpuTypes": [g for t in rows if t.get("latest", True) for g in t["gpuTypes"]]}
        query = {"cursor": text(q["cursor"])} if "cursor" in q else {}
        if action == "queue":
            if "state" in q:
                require(q["state"] in ("all", "queued", "dispatched", "placed", "expired", "cancelled", "failed"))
                query["state"] = q["state"]
            data = get("gpu-queue", query=query)
            rows = [public_fields(r, QUEUE) for r in _items(data.get("entries"))]
        else:
            data = get("snapshots", query=query)
            rows = [_snapshot(r) for r in _items(data.get("snapshots"))]
        cursor = data.get("nextCursor")
        require(cursor is None or isinstance(cursor, str), "invalid_pagination", 502)
        return {action: rows, "nextCursor": cursor}

    def _operation(self, ctx, data, action=None, mid=None):
        row = public_fields(data, "id machineId type state createdAt updatedAt scheduledAt forkMade forkInherited")
        require(re.fullmatch(r"op_[A-Za-z0-9_-]+", str(row.get("id")))
                and re.fullmatch(r"m_[A-Za-z0-9_-]+", str(row.get("machineId")))
                and row.get("state") in ("queued", "running", "succeeded", "failed")
                and row.get("type") in ("create", "fork", "start", "resume", "stop", "suspend", "delete",
                                        "restore", "resize", "move", "migrate"), "invalid_operation", 502)
        if action:
            expected = {"fork": ("create", "fork"), "configure": ("resize", "move", "migrate")}
            require(row["type"] in expected.get(action, (action,)) and
                    (action in ("create", "fork") or row["machineId"] == mid), "operation_mismatch", 502)
        if isinstance(data.get("machine"), dict):
            row["machine"] = self._machine(ctx, data["machine"], row["machineId"])
        error = public_fields(data.get("error"), "code retryAfterSeconds")
        if error.get("code") in SAFE_CODES | COMPUTE_CODES:
            row["error"] = error
        return row

    def _settle(self, ctx, result):
        with self.g.lock:
            store = self.g.store
            ident = store.get("compute_operation", ctx.account + ":" + result["id"])
            audit = store.get("request", ident) if ident else None
            if audit and audit["version"] == ctx.version and audit["outcome"] == "PENDING":
                require(audit["resultMachineId"] == result["machineId"], "operation_mismatch", 502)
                self.g._finish(audit, TERMINAL[result["state"]])

    def _machine(self, ctx, data, mid):
        self.g._machine_shape(data)
        require(data["id"] == mid and (not ctx.org or data.get("orgId") == ctx.org),
                "machine_context_mismatch", 502)
        return self.g._view(data, specs=True)

    def _prepare(self, ctx, mid, action, options):
        path = "/v1/machines"
        machine = self.g.detail(ctx.account, mid, ctx=ctx, specs=True) if mid else {}
        template = options.get("templateId", machine.get("template", {}).get("id", ""))
        template = text(template, 256, empty=True).split("@")[0]
        mac = template == "macos"
        spec = machine.get("spec", {})
        gpu = spec.get("gpus") or spec.get("gpuType") or options.get("gpu") or template in ("gpu", "gpu-metal")
        if "networkPolicy" in options:
            require(not (gpu or mac or template.startswith("windows")), "network_policy_unsupported")
        if gpu or mac:
            require("vcpus" not in options, "spec_not_allowed")
        if gpu and (action == "fork" or action == "snapshot" and
                    (options.get("rootOnly") or machine["state"] != "stopped")):
            raise GatewayError("operation_conflict", 409)
        if mid:
            path += "/" + mid
        if action == "cancel":
            qid = options["queueId"]
            require(machine.get("queue", {}).get("id") == qid, "queue_mismatch", 409)
            return "DELETE", "/v1/" + ("mac" if mac else "gpu") + "-queue/" + qid, None
        if action == "configure":
            if "apply" in options:
                require(machine["state"] == "running", "machine_not_running", 409)
            return "PATCH", path, options
        if action == "start":
            require(machine["state"] == "stopped", "machine_not_stopped", 409)
        if action in ("suspend", "stop"):
            require(machine["state"] == "running", "machine_not_running", 409)
        if action in ("snapshot", "fork"):
            require(machine["state"] in ("running", "stopped"), "operation_conflict", 409)
        if action == "suspend":
            require(not mac and spec.get("gpuType") not in ("h100", "rtx5090", "rtx4090")
                    and machine.get("suspendable", True), "suspend_unsupported", 409)
        if mac and action in ("create", "start", "fork"):
            require(options.get("acceptMinimumLease"), "minimum_lease_required")
        if "queue" in options:
            queue = options["queue"]
            require(mac or gpu or options.get("snapshotId"))
            require(mac or not queue.get("autoLease") and queue.get("maxWaitSeconds", 3600) <= 86400)
        if action in ("create", "start"):
            options = dict(options, vault=False)
        if action == "create":
            options["secrets"] = []
        else:
            path += "/" + ("snapshots" if action == "snapshot" else action)
        return "POST", path, options

    def write(self, action, body, idempotency):
        require(action in ACTIONS, "route_not_found", 404)
        fields(body, ("accountId", "options", "confirm") if action == "create"
               else ("accountId", "machineId", "options", "confirm"))
        require(body.get("confirm") is True, "confirmation_required")
        require(re.fullmatch(r"[A-Za-z0-9_-]{8,128}", text(idempotency)))
        options = body.get("options", {})
        _options(action, options)
        aid = identifier(body.get("accountId"), "a_")
        if action == "create":
            ctx, mid = self.g.context(aid), None
        else:
            ctx, mid = self.g._resolve({"accountId": aid, "machineId": body.get("machineId")})
        fingerprint = hashlib.sha256(json.dumps([ctx.version, action, body], sort_keys=True).encode()).hexdigest()
        store = self.g.store

        def prior_result():
            prior = store.get("compute", idempotency)
            if prior:
                require(prior["digest"] == fingerprint, "idempotency_conflict", 409)
                if "result" in prior:
                    return prior["result"]
                error = GatewayError(**prior["error"])
                error.request_id = prior["requestId"]
                raise error

        # Concurrent callers may both preflight. Only the lock holder reserves the write.
        if (prior := prior_result()) is not None:
            return prior
        method, path, payload = self._prepare(ctx, mid, action, options)
        with self.g.lock:
            if (prior := prior_result()) is not None:
                return prior
            audit = self.g._accept(ctx, mid, action)
            record = dict(digest=fingerprint, requestId=audit["id"],
                          error=dict(code="operation_unresolved", status=409, outcome="UNKNOWN"))
            store.put("compute", idempotency, record)
        try:
            status, data = self.g._call(ctx, method, path, body=payload, idempotency=audit["id"])
            if action == "cancel":
                require(data.get("id", options["queueId"]) == options["queueId"]
                        and data.get("machineId", mid) == mid, "queue_mismatch", 502)
                result = dict(public_fields(data, QUEUE), id=options["queueId"], machineId=mid)
            elif action == "snapshot":
                result = _snapshot(data)
                require(result.get("sourceMachineId", mid) == mid, "snapshot_mismatch", 502)
            elif action == "configure" and status == 200 and "machineId" not in data:
                result = self._machine(ctx, data, mid)
            else:
                result = self._operation(ctx, data, action, mid)
                audit["operationId"] = result["id"]
                if action == "create":
                    audit["machineId"] = result["machineId"]
        except GatewayError as exc:
            if exc.status >= 500 and exc.upstream_status is None:
                exc.outcome = "UNKNOWN"
            exc.request_id = audit["id"]
            record["error"] = dict(code=exc.code, status=exc.status, outcome=exc.outcome,
                                   upstream_status=exc.upstream_status)
            store.put("compute", idempotency, record)
            self.g._finish(audit, exc.outcome, error=exc.code)
            raise
        record["result"] = result
        del record["error"]
        store.put("compute", idempotency, record)
        if "operationId" in audit:
            with self.g.lock:
                audit["resultMachineId"] = result["machineId"]
                self.g._finish(audit, TERMINAL.get(result["state"], "PENDING"))
                store.put("compute_operation", ctx.account + ":" + result["id"], audit["id"])
        else:
            self.g._finish(audit, "FAILED" if result.get("state") == "failed" else "SUCCEEDED")
        return result
