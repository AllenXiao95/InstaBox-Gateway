"""Fixed-target task submission, reconciliation and one local monitor loop."""
from contextlib import suppress
import hashlib
import json
import secrets
import shutil
import subprocess
import sys
import threading
import time

from .errors import GatewayError
from .files import previous_submission, submission_key
from .gateway import fields, require, text
from .store import now
from .workspaces import RUNNER

TERMINAL = ("succeeded", "failed", "cancelled", "blocked")


def desktop_notify(task):
    # Only safe generated metadata, never command text, raw output or credentials.
    title = "InstaBox Gateway"
    message = task["id"] + " · " + task["status"] + " · " + task.get("verification", "not_requested")
    if task.get("machineId"):
        message += " · " + task["machineId"]
    try:
        if sys.platform == "darwin":
            script = "on run argv\ndisplay notification (item 1 of argv) with title (item 2 of argv)\nend run"
            argv = ["osascript", "-e", script, message, title]
        elif sys.platform.startswith("linux") and shutil.which("notify-send"):
            argv = ["notify-send", title, message]
        else:
            return "unavailable"
        result = subprocess.run(argv, capture_output=True, timeout=5)
        return "submitted" if result.returncode == 0 else "unavailable"
    except (OSError, subprocess.TimeoutExpired):
        return "unavailable"


class Monitor:
    def __init__(self, gateway):
        self.g = gateway
        self.stop_event = threading.Event()
        self.thread = None
        self.lock = threading.RLock()

    def start_monitor(self):
        self.thread = threading.Thread(target=self._monitor, name=self.thread_name, daemon=True)
        self.thread.start()

    def close(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(timeout=self.join_timeout)

    def _monitor(self):
        while not self.stop_event.is_set():
            for row in self.g.store.rows(self.kind):
                if self.stop_event.is_set():
                    return
                if row["status"] in TERMINAL:
                    self.g.tasks.notify(row)
                else:
                    self._poll(row)
            self.stop_event.wait(self.period)


class Tasks(Monitor):
    kind = "task"
    thread_name = "igw-task-monitor"
    period = 10
    join_timeout = 40

    def _poll(self, row):
        with suppress(GatewayError):  # refresh persists unavailable; never replay a write.
            self.refresh(row["id"])

    def get(self, ident):
        row = self.g.store.get("task", text(ident, 100))
        require(row is not None, "task_not_found", 404)
        return row

    def public(self, row):
        value = {k: v for k, v in row.items() if k not in ("encryptedSpec", "submissionHash")}
        if row["status"] not in TERMINAL and row.get("observation") == "available" and time.time() - row.get("observedAt", 0) > 30:
            value["observation"] = "stale"
        return value

    def call(self, row, action, **extra):
        spec = json.loads(self.g.store.decrypt(row["encryptedSpec"], row["id"]))
        workspace = self.g.workspaces.get(row["workspaceId"])
        argv = ["python3", row["runner"], action]
        if row.get("source") == "external":
            require(action in ("status", "logs"), "external_task_readonly", 409)
            argv = ["python3", "-c", RUNNER, "watch-" + action]
        spec.update(root=workspace["remoteRoot"], fileRoot=self.g.settings()["fileRoot"])
        return self.g.workspaces.guest_json(row["bindingId"], argv, "task_query_failed",
                                            timeoutSeconds=15, stdin=json.dumps({**spec, **extra}))

    def watch(self, body, submission_id):
        fields(body, ("workspaceId", "statusPath", "stdoutPath", "stderrPath"))
        return self._register(body, submission_key(submission_id), external=True)

    def submit(self, body, submission_id):
        commands = ("argv", "preflightArgv", "verifyArgv", "resumeArgv")
        fields(body, ("workspaceId", "cwd", "expectedCommit", "mode", *commands))
        require(body.get("mode", "background_task") == "background_task", "invalid_task_mode")
        submission_key(submission_id)
        for key in commands:
            if key in body:
                argv = body[key]
                require(isinstance(argv, list) and 0 < len(argv) <= 1024)
                require(sum(len(text(arg, 65536, empty=True).encode()) + 1 for arg in argv) < 65536 and argv[0])
        require("argv" in body)
        return self._register(body, submission_id)

    def _register(self, body, submission_id, *, external=False):
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        store = self.g.store
        with self.lock:
            previous = previous_submission(store.rows("task"), submission_id, submissionHash=digest)
            if previous:
                return self.public(previous)  # GET status to reconcile, never repeat start.
            workspace = self.g.workspaces.get(body.get("workspaceId"))
            ident = "t_" + secrets.token_hex(12)
            row = dict(id=ident, workspaceId=workspace["id"], bindingId=workspace["bindingId"],
                       mode="background_task", status="pending", verification="not_requested", createdAt=now(),
                       submissionId=submission_id, submissionHash=digest)
            if external:
                text(body.get("statusPath"))
                for key in ("statusPath", "stdoutPath", "stderrPath"):
                    if key in body:
                        self.g.workspaces.file_path(workspace["id"], body[key])
                row.update(source="external", dispatch="confirmed", runner=None)
                spec = dict(body)
            else:
                spec = self._prepare(row, workspace, body)
            binding = store.get("binding", row["bindingId"])
            row.update(accountId=binding["accountId"], machineId=binding["machineId"],
                       encryptedSpec=store.encrypt(json.dumps(dict(spec, taskId=ident)), ident))
            store.put("task", ident, row)
            return self.refresh(ident) if external else self._start(row, workspace, spec)

    def _prepare(self, row, workspace, body):
        probe = self.g.workspaces.probe(workspace, cwd=body.get("cwd", "."))
        git = probe["git"]
        if "expectedCommit" in body:
            text(body["expectedCommit"], 64)
            require(git and git["commit"] == body["expectedCommit"], "workspace_commit_changed", 409)
        spec = {k: v for k, v in body.items() if k not in ("mode", "workspaceId")}
        if git:
            spec["expectedCommit"] = git["commit"]
            if git["inputInventoryComplete"]:
                inputs = {k: git[k] for k in ("commit", "dirtyInputs")}
                spec["expectedInputHash"] = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
        runner = workspace["remoteRoot"] + "/.igw/runner-" + hashlib.sha256(RUNNER.encode()).hexdigest()[:16] + ".py"
        row.update(observation="available", dispatch="preparing", gitBefore=git, runner=runner,
                   resumeConfigured="resumeArgv" in spec, verifyConfigured="verifyArgv" in spec,
                   preflight={"passed": True, "checkedAt": now(), "workspace": probe})
        return spec

    def _start(self, row, workspace, spec):
        ident, runner = row["id"], row["runner"]
        try:
            if "preflightArgv" in spec:
                result = self.g.workspaces.execute(workspace["id"], {"argv": spec["preflightArgv"], "cwd": spec.get("cwd", ".")})
                row["preflight"]["exitCode"] = result["result"]["exitCode"]
                row["preflight"]["passed"] = result["outcome"] == "SUCCEEDED" and not result["result"]["truncated"]
                require(row["preflight"]["passed"], "task_preflight_failed", 409)
            self.g.workspaces.probe(workspace, path=runner, prepareRunner=True)
            self.g.file({"bindingId": row["bindingId"]}, runner, RUNNER.encode())
            row.update(dispatch="unknown")
            self.g.store.put("task", ident, row)  # Persist before the non-idempotent request.
            self._record(row, self.call(row, "start"), started=True)
        except GatewayError as exc:
            row.update(observation="unavailable", error=exc.code)
            if row["dispatch"] == "preparing":
                row.update(status="blocked", dispatch="not_started")
        self.g.store.put("task", ident, row)
        return self.public(row)

    @staticmethod
    def _record(row, state, *, started=False):
        allowed = ("status", "verification", "phase", "exitCode", "gitBefore", "gitAfter", "startedAt", "finishedAt", "error")
        if not started:
            require(state.get("status") in ("pending", "running", *TERMINAL), "invalid_task_state", 502)
            allowed += ("verificationEvidence", "terminationScope", "externalResourcesUnverified")
            row.pop("error", None)  # A recovered observation clears a transient failure.
        row.update((k, state[k]) for k in allowed if k in state)
        row.update(observation="available", lastObservedAt=now(), observedAt=time.time())
        if started or state.get("error") != "task_not_found":
            row["dispatch"] = "confirmed"

    def refresh(self, ident):
        with self.lock:
            row = self.get(ident)
            if row["status"] not in TERMINAL:
                try:
                    self._record(row, self.call(row, "status"))
                except GatewayError as exc:
                    row.update(observation="unavailable", error=exc.code)
                self.g.store.put("task", ident, row)
            self.notify(row)
            return self.public(row)

    def notify(self, row):
        if row["status"] not in TERMINAL:
            return
        with self.lock:
            if self.g.store.get("task_event", row["id"]):
                return
            event = dict(id=row["id"], status=row["status"], createdAt=now(), read=False, desktop="pending")
            self.g.store.put("task_event", row["id"], event)
            event["desktop"] = desktop_notify(row)
            self.g.store.put("task_event", row["id"], event)

    def control(self, ident, action, submission_id=None):
        row = self.get(ident)
        require(row.get("source") != "external", "external_task_readonly", 409)
        if action == "cancel":
            self.call(row, "cancel")
            return self.refresh(ident)
        spec = json.loads(self.g.store.decrypt(row["encryptedSpec"], ident))
        key = "resumeArgv" if action == "resume" else "verifyArgv"
        require(key in spec, "checkpoint_resume_not_configured" if action == "resume" else "verification_not_configured", 409)
        require(row["status"] in TERMINAL, "task_still_running", 409)
        body = {k: spec[k] for k in ("expectedCommit", "preflightArgv", "verifyArgv") if k in spec}
        body.update(workspaceId=row["workspaceId"], cwd=spec.get("cwd", "."))
        if action == "resume":
            body.update(argv=spec[key], resumeArgv=spec[key])
        else:
            body["argv"] = ["python3", "-c", "pass"]
        result = self.submit(body, submission_id)
        child = self.get(result["id"])
        child.update(parentTaskId=ident, attempt=row.get("attempt", 1) + 1)
        self.g.store.put("task", child["id"], child)
        return self.public(child)
