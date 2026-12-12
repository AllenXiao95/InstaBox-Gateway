"""Explicit workspace context and mistake prevention, not a Shell sandbox."""
import json
from pathlib import Path
import secrets

from .errors import GatewayError
from .files import LIST_FILES, checked_path, relative_path
from .gateway import fields, require, text
RUNNER = Path(__file__).with_name("remote_runner.py").read_text(encoding="utf-8")


class Workspaces:
    def __init__(self, gateway):
        self.g = gateway

    def get(self, ident):
        value = self.g.store.get("workspace", text(ident, 100))
        require(value is not None, "workspace_not_found", 404)
        self.g._resolve({"bindingId": value["bindingId"]})
        return value

    def guest_json(self, binding_id, argv, error, status=502, **options):
        result = self.g.execute(dict(target={"bindingId": binding_id}, argv=argv, **options))
        try:
            value = json.loads(result["result"]["stdout"])
        except (ValueError, KeyError):
            raise GatewayError(error, 502) from None
        require(result["outcome"] == "SUCCEEDED" and not result["result"]["truncated"]
                and isinstance(value, dict) and "runnerError" not in value, error, status)
        return value

    def probe(self, workspace, **extra):
        if "cwd" in extra:
            text(extra["cwd"])
        spec = dict(root=workspace["remoteRoot"], fileRoot=self.g.settings()["fileRoot"], **extra)
        return self.guest_json(workspace["bindingId"], ["python3", "-c", RUNNER, "probe"],
                               "workspace_probe_failed", 409, stdin=json.dumps(spec))

    def create(self, body):
        fields(body, ("name", "bindingId", "remoteRoot", "localRoot"))
        binding = self.g.store.get("binding", text(body.get("bindingId"), 100))
        require(binding is not None, "binding_not_found", 404)
        root = self.g.file_path(body.get("remoteRoot"))
        require(".igw" not in root.split("/"), "workspace_reserved_path")
        local = str(Path(text(body.get("localRoot"))).expanduser().resolve())
        require(Path(local).is_dir(), "local_workspace_missing")
        value = dict(id="w_" + secrets.token_hex(12), name=text(body.get("name"), 100),
                     bindingId=binding["id"], remoteRoot=root, localRoot=local)
        value["git"] = self.probe(value, create=True)["git"]
        self.g.store.put("workspace", value["id"], value)
        return value

    def execute(self, ident, body, kind="exec"):
        workspace = self.get(ident)
        require("target" not in body, "workspace_target_conflict")
        if kind == "git":
            fields(body, ("argv",))
            require(body.get("argv") in (["status", "--porcelain=v1"], ["diff", "--stat"], ["rev-parse", "HEAD"]),
                    "git_readonly_arguments_required")
            probe = self.probe(workspace)
            require(probe["git"] is not None, "workspace_not_a_repository", 409)
            argv = ["python3", "-c", "import os,subprocess,sys; e={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}; sys.exit(subprocess.call(sys.argv[1:],env=e))",
                    "git", "-C", workspace["remoteRoot"], *body["argv"]]
            body = {"argv": argv}
        else:
            probe = self.probe(workspace, cwd=body.get("cwd", "."))
            require(not any(k.startswith("GIT_") for k in body.get("envs", {})), "git_environment_denied")
        result = self.g.execute({**body, "target": {"bindingId": workspace["bindingId"]}, "cwd": probe["cwd"]})
        result.update(workspaceId=ident, location="remote", gitBefore=probe["git"], gitAfter=self.probe(workspace)["git"])
        return result

    def file_path(self, ident, value):
        workspace = self.get(ident)
        probe = self.probe(workspace, path=relative_path(value))
        return {"bindingId": workspace["bindingId"]}, probe["path"]

    def persistent_path(self, binding_id, path, *, directory=False):
        self.g._resolve({"bindingId": text(binding_id, 100)})
        return checked_path(self.g, binding_id, self.g.settings()["fileRoot"], path, directory, "workspace_path_denied")

    def list_persistent(self, binding_id, path=".", offset=0):
        absolute = self.persistent_path(binding_id, path, directory=True)
        return self._list_files(binding_id, self.g.settings()["fileRoot"], path, absolute, offset)

    def list_files(self, ident, path=".", offset=0):
        workspace = self.get(ident)
        require(type(offset) is int and 0 <= offset <= 100000, "invalid_offset")
        if path == ".":
            self.probe(workspace)
            absolute = workspace["remoteRoot"]
        else:
            _, absolute = self.file_path(ident, path)
        return dict(workspaceId=ident, **self._list_files(workspace["bindingId"], workspace["remoteRoot"], path, absolute, offset))

    def _list_files(self, binding_id, root, path, absolute, offset):
        require(type(offset) is int and 0 <= offset <= 100000, "invalid_offset")
        argv = ["python3", "-c", LIST_FILES, absolute, str(offset)]
        value = self.guest_json(binding_id, argv, "workspace_listing_failed")
        require(isinstance(value.get("entries"), list), "workspace_listing_failed", 502)
        return dict(bindingId=binding_id, root=root, path=path, **value)
