import argparse
import getpass
import json
import os
import sqlite3
import sys
import time
import webbrowser
from contextlib import closing
from pathlib import Path

from cryptography.exceptions import InvalidTag

from .auth import local_request
from .errors import GatewayError
from .runtime import ProcessLock, control_service, launch_background, read_instance, run_server
from .store import Store


def default_directory():
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "InstaBoxGateway"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "InstaBoxGateway"
    return Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "instabox-gateway"


def open_console(directory):
    record, reply = local_request(directory, "ticket")
    return webbrowser.open(f"http://127.0.0.1:{record['port']}/#login=" + reply["ticket"])


def control(directory, command):
    stop = command == "stop"
    if (directory / "local-access.json").exists():
        _, record = local_request(directory, command)
        if stop:
            deadline = time.monotonic() + 45
            while read_instance(directory) is not None:
                if time.monotonic() >= deadline:
                    raise GatewayError("service_stop_timeout")
                time.sleep(.05)
    elif read_instance(directory) is None:
        print("No managed local service is recorded for this data directory.")
        print("For a legacy foreground instance, use Ctrl+C in its terminal.")
        return
    else:
        with closing(Store(directory, getpass.getpass("Store passphrase: "))) as store:
            record = control_service(directory, store.token("admin"), stop=stop)
    if record is None:
        print("No managed local service is recorded for this data directory.")
    elif stop:
        print("Local service stopped. Upstream machines and processes were not stopped.")
    else:
        print(f"Running (PID {record['pid']}): http://127.0.0.1:{record['port']}")


def worker_password(foreground):
    if not foreground:
        raise GatewayError("invalid_worker_mode")
    try:
        password = json.loads(sys.stdin.buffer.readline(1024 * 1024))["password"]
        if not isinstance(password, str):
            raise ValueError
        return password
    except (ValueError, KeyError, TypeError):
        raise GatewayError("invalid_worker_input") from None
    finally:
        sys.stdin.close()


def running(directory, port):
    # An unlocked directory can contain stale records from a crashed service.
    record = read_instance(directory)
    if record:
        try:
            ProcessLock(directory).close()
        except GatewayError as exc:
            if exc.code != "server_already_running":
                raise
            if port is not None and port != record["port"]:
                raise GatewayError("service_port_mismatch")
            return True
    return False


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local InstaBox Gateway (never loads .env)")
    parser.add_argument("--data-dir", type=Path, default=default_directory())
    sub = parser.add_subparsers(dest="command", required=True)
    up = sub.add_parser("up", help="Initialize if needed, start or reuse Gateway and open the console")
    up.add_argument("--port", type=int, help="Default 18761, or the running service port")
    up.add_argument("--no-open", dest="open", action="store_false", help="Skip browser launch")
    sub.add_parser("init", help="Initialize encrypted storage and display both local tokens")
    serve = sub.add_parser("serve", help="Unlock and start the local service in the background")
    serve.add_argument("--port", type=int, default=18761)
    serve.add_argument("--foreground", action="store_true", help="Keep serving in this terminal")
    serve.add_argument("--open", action="store_true", help="Open a signed-in console after background startup")
    serve.add_argument("--_worker", action="store_true", help=argparse.SUPPRESS)
    sub.add_parser("status", help="Check local service identity; legacy services require a passphrase")
    sub.add_parser("stop", help="Stop this local service, without stopping upstream machines")
    sub.add_parser("open", help="Open the running console, without copying a management token")
    token = sub.add_parser("token", help="Display a local Gateway token (never an upstream Key)")
    token.add_argument("role", choices=("admin", "execution"))
    args = parser.parse_args(argv)
    command, directory = args.command, args.data_dir.expanduser().resolve()
    worker = command == "serve" and args._worker
    try:
        if command == "open":
            open_console(directory)
            print("Opened the local console. The single-use login ticket expires in 60 seconds.")
            return 0
        if command in ("serve", "up") and args.port is not None and not 1 <= args.port <= 65535:
            raise GatewayError("invalid_port")
        if command in ("status", "stop"):
            control(directory, command)
            return 0
        if command == "up" and running(directory, args.port):
            control(directory, "status")
        else:
            create = command == "init" or command == "up" and not (directory / "gateway.sqlite3").exists()
            if create and command == "up":
                print("Create an encrypted store. Choose a passphrase of at least 12 characters.")
            password = worker_password(args.foreground) if worker else getpass.getpass("Store passphrase: ")
            if create and password != getpass.getpass("Repeat passphrase: "):
                raise GatewayError("passphrase_mismatch")
            store = Store(directory, password, create=create)
            if command == "serve" and args.foreground:
                del password
                run_server(store, args.port, worker=worker)
                return 0
            with closing(store):
                if command == "token":
                    print(store.token(args.role))
                    return 0
                if command == "init":
                    print("Encrypted store initialized.")
                    print("Management token: " + store.token("admin"))
                    print("Execution token: " + store.token("execution"))
                    print("Keep these local credentials private. Run igw serve to start in the background.")
                    return 0
            port = args.port or 18761
            result = launch_background(directory, password, port)
            del password
            print(f"InstaBox Gateway started in background (PID {result['pid']}): http://127.0.0.1:{port}")
            print("Use igw status or igw stop to manage this local service.")
        if args.open and not open_console(directory) and command == "up":
            print("No browser opened. Run igw open from a desktop session.")
        return 0
    except KeyboardInterrupt:
        return 0
    except GatewayError as exc:
        error = exc.code
    except OSError:
        error = "local_storage_or_port_unavailable"
    except (ValueError, sqlite3.DatabaseError, InvalidTag):
        error = "local_store_invalid"
    if worker:
        print(json.dumps({"error": error}), flush=True)
    else:
        print(error, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
