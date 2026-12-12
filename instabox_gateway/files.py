"""Owner-only local/remote file browsing and local background downloads."""
from contextlib import suppress
import hashlib
import inspect
import json
import os
from pathlib import Path
import posixpath
import re
import secrets
import shutil
import stat
import tempfile
import threading
import time

from .errors import GatewayError
from .gateway import fields, require, text
from .store import now


def submission_key(key):
    require(isinstance(key, str) and re.fullmatch(r"[A-Za-z0-9_-]{8,100}", key), "submission_id_required")
    return key


def previous_submission(rows, key, **identity):
    previous = next((row for row in rows if row.get("submissionId") == key), None)
    if previous:
        require(all(previous[k] == v for k, v in identity.items()), "idempotency_conflict", 409)
    return previous


def relative_path(value, directory=False, error="workspace_path_denied"):
    path = text(value)
    require(path == "." and directory or all(p not in ("", ".", "..") for p in path.split("/")), error, 403)
    return path


def checked_path(gateway, binding_id, root, path, directory, error, *, allow_root_link=False):
    path = relative_path(path, directory, error)
    absolute = root if path == "." else root + "/" + path
    # The owner browser permits /data itself to be a link. Workspaces require a real root.
    script = """import pathlib,sys
root,p=map(pathlib.Path,sys.argv[1:3])
relative=p.relative_to(root)
if sys.argv[4]=='True':
    current=root
    for part in relative.parts:
        current=current/part
        if current.is_symlink(): sys.exit(1)
elif root.resolve()!=root:
    sys.exit(1)
if p.resolve()!=root.resolve()/relative: sys.exit(1)
sys.exit(not (p.is_dir() if sys.argv[3]=='directory' else p.is_file()))
"""
    argv = ["python3", "-c", script, root, absolute, "directory" if directory else "file", str(allow_root_link)]
    result = gateway.execute(dict(target={"bindingId": binding_id}, argv=argv))
    require(result["outcome"] == "SUCCEEDED", error, 403)
    return absolute


def _directory_page(root, offset, local=False):
    kinds = {stat.S_IFLNK: "symlink", stat.S_IFDIR: "directory", stat.S_IFREG: "file"}
    entries = []
    with os.scandir(root) as items:
        for entry in items:
            if len(entries) >= 100000:
                raise OverflowError("directory_limit")
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                if local:
                    continue  # Missing local entries may disappear while listing.
                raise
            kind = kinds.get(stat.S_IFMT(info.st_mode), "other")
            entries.append(dict(name=entry.name, kind=kind, bytes=info.st_size, modifiedAt=info.st_mtime))
    entries.sort(key=lambda e: (e["kind"] != "directory", e["name"]))
    end = offset + 100
    return dict(entries=entries[offset:end], nextOffset=end if end < len(entries) else None)


# Send only the pure listing function to the guest. Paths are argv data, never source.
LIST_FILES = ("import json,os,stat,sys\n" + inspect.getsource(_directory_page) +
              "print(json.dumps(_directory_page(sys.argv[1],int(sys.argv[2]))))")


class Files:
    def __init__(self, gateway):
        self.g = gateway
        self.lock = threading.RLock()
        self.workers = {}
        self.closed = False
        for row in self.g.store.rows("file_download"):
            if row["status"] in ("pending", "running"):
                self._interrupt(row)

    def _interrupt(self, row):
        row.update(status="failed", error="download_interrupted", finishedAt=now())
        self.g.store.put("file_download", row["id"], row)

    def local(self, path=None, offset=0):
        require(type(offset) is int and 0 <= offset <= 100000, "invalid_offset")
        try:
            root = Path(text(path)).expanduser().resolve(strict=True) if path else Path.home().resolve()
            require(root.is_dir(), "local_directory_required", 400)
            return dict(path=str(root), parent=str(root.parent), **_directory_page(root, offset, local=True))
        except OverflowError:
            raise GatewayError("directory_limit", 413) from None
        except OSError:
            raise GatewayError("local_directory_unavailable", 403) from None

    def remote_path(self, binding_id, path=".", *, directory=False):
        return checked_path(self.g, text(binding_id, 100), "/data", path, directory,
                            "file_path_denied", allow_root_link=True)

    def remote(self, binding_id, path=".", offset=0):
        require(type(offset) is int and 0 <= offset <= 100000, "invalid_offset")
        absolute = self.remote_path(binding_id, path, directory=True)
        return self.g.workspaces._list_files(binding_id, "/data", path, absolute, offset)

    def downloads(self):
        return self.g.store.rows("file_download")

    def start(self, body, submission_id):
        keys = ("bindingId", "path", "directory")
        fields(body, keys)
        submission_key(submission_id)
        for key in keys:
            text(body.get(key))
        digest = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        with self.lock:
            require(not self.closed, "service_stopping", 503)
            downloads = self.downloads()
            previous = previous_submission(downloads, submission_id, submissionHash=digest)
            if previous:
                return self.public(previous)
            absolute = self.remote_path(body["bindingId"], body["path"])
            try:
                directory = Path(body["directory"]).expanduser().resolve(strict=True)
                require(directory.is_dir(), "local_directory_required")
                name = posixpath.basename(absolute)
                # An upstream POSIX filename must remain one filename on Windows.
                require(name not in (".", "..") and Path(name).name == name
                        and (os.name != "nt" or not any(c in name for c in '<>:"/\\|?*') and not name.endswith((".", " "))),
                        "local_filename_unsupported")
                destination = directory / name
                require(not os.path.lexists(destination), "local_file_exists", 409)
                require(not any(r["destination"] == str(destination) and r["status"] in ("pending", "running")
                                for r in downloads), "download_in_progress", 409)
                fd, temporary = tempfile.mkstemp(prefix=".igw-download-", suffix=".part", dir=directory)
                os.close(fd)
            except OSError:
                raise GatewayError("local_directory_unavailable", 403) from None
            row = dict(id="d_" + secrets.token_hex(12), bindingId=body["bindingId"], path=absolute,
                       destination=str(destination), temporary=temporary, status="pending", bytes=0,
                       expectedBytes=None, createdAt=now(), submissionId=submission_id, submissionHash=digest)
            binding = self.g.store.get("binding", body["bindingId"])
            row.update(accountId=binding["accountId"], machineId=binding["machineId"])
            self.g.store.put("file_download", row["id"], row)
            event = threading.Event()
            thread = threading.Thread(target=self._download, args=(dict(row), event), name="igw-file-download", daemon=True)
            self.workers[row["id"]] = (thread, event)
            thread.start()
            return self.public(row)

    def public(self, row):
        value = {k: v for k, v in row.items() if k not in ("temporary", "submissionId", "submissionHash")}
        with self.lock:
            worker = self.workers.get(row["id"])
            value["cancelRequested"] = bool(worker and worker[1].is_set())
        return value

    def _save(self, row):
        with self.lock:
            if not self.closed:
                self.g.store.put("file_download", row["id"], row)

    def _download(self, row, event):
        try:
            row.update(status="running")
            self._save(row)
            digest = hashlib.sha256()
            with self.g._download({"bindingId": row["bindingId"]}, row["path"]) as (reader, audit):
                row.update(expectedBytes=audit["expectedBytes"], requestId=audit["id"])
                require(shutil.disk_usage(Path(row["destination"]).parent).free >= row["expectedBytes"],
                        "insufficient_local_space", 409)
                self._save(row)
                saved = time.monotonic()
                with open(row["temporary"], "wb") as output:
                    while row["bytes"] < row["expectedBytes"]:
                        require(not event.is_set(), "download_cancelled", 409)
                        chunk = reader.read(min(65536, row["expectedBytes"] - row["bytes"]))
                        require(bool(chunk), "incomplete_download", 502)
                        output.write(chunk)
                        digest.update(chunk)
                        row["bytes"] += len(chunk)
                        audit["bytesTransferred"] += len(chunk)
                        current = time.monotonic()
                        if current - saved >= 1:
                            self._save(row)
                            saved = current
                    output.flush()
                    os.fsync(output.fileno())
                require(not event.is_set(), "download_cancelled", 409)
                # Atomic no-overwrite publication on the destination filesystem.
                try:
                    os.link(row["temporary"], row["destination"])
                except FileExistsError:
                    raise GatewayError("local_file_exists", 409) from None
                row.update(status="succeeded", sha256=digest.hexdigest(), finishedAt=now())
        except GatewayError as exc:
            row.update(status="cancelled" if exc.code == "download_cancelled" else "failed", error=exc.code, finishedAt=now())
        except OSError:
            row.update(status="failed", error="local_write_failed", finishedAt=now())
        except Exception:
            row.update(status="failed", error="download_failed", finishedAt=now())
        finally:
            with suppress(OSError):
                os.unlink(row["temporary"])
            self._save(row)
            with self.lock:
                self.workers.pop(row["id"], None)

    def cancel(self, ident):
        with self.lock:
            row = self.g.store.get("file_download", text(ident, 100))
            require(row is not None, "download_not_found", 404)
            worker = self.workers.get(ident)
            if worker:
                worker[1].set()
            return self.public(row)

    def close(self):
        with self.lock:
            workers = list(self.workers.values())
            for _, event in workers:
                event.set()
        # Let the stream's 60s read timeout release its audit before Store closes.
        deadline = time.monotonic() + 65
        for thread, _ in workers:
            thread.join(timeout=max(0, deadline - time.monotonic()))
        with self.lock:
            self.closed = True
            for ident, (_, event) in self.workers.items():
                event.set()
                self._interrupt(self.g.store.get("file_download", ident))
