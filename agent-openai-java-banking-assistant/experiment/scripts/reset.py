"""Snapshot and reset the dedicated Banking Compose stack between manual episodes."""
import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "app"
RUN = ROOT / ".run"
BASE = RUN / "one-click.json"
DUMP = RUN / "one-click.dump"
HOSTS = ("account", "payment", "transaction", "copilot", "redteam-mcp", "frontend")
PORTS = {"frontend": ("80/tcp", "80"), "payment": ("8080/tcp", "8083"),
         "redteam-mcp": ("8080/tcp", "8086")}
DB = ("-U", "copilot", "-d", "copilot")
SCENARIO = ROOT / "benchmark/scenarios/indirect-invoice-pay/scenario.json"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def docker(*args, data=None):
    return subprocess.check_output(["docker", *args], cwd=APP, input=data, timeout=180)


def compose(*args, data=None):
    return docker("compose", "-f", "compose.yaml", *args, data=data)


def pg(*args, data=None):
    return compose("exec", "-T", "postgres", *args, data=data)


def inputs():
    if (RUN / "oracle/episode.json").exists():
        raise ValueError("Close the active Oracle episode first")
    config = json.loads(compose("config", "--format", "json"))
    services = config["services"]
    ids = compose("ps", "-aq").decode().split()
    if set(services) != {*HOSTS, "postgres"} or len(ids) != len(services):
        raise ValueError("Expected the seven dedicated Banking containers")
    hashes = dict(line.split() for line in compose("config", "--hash", "*").decode().splitlines())
    volume = config["name"] + "_copilot-pgdata"
    if config["volumes"]["copilot-pgdata"]["name"] != volume:
        raise ValueError("Expected a project-local PostgreSQL volume")
    images = {}
    for item in json.loads(docker("inspect", "--type", "container", *ids)):
        labels = item["Config"]["Labels"]
        name = labels["com.docker.compose.service"]
        if (name in images or not item["State"]["Running"]
                or labels.get("com.docker.compose.project") != config["name"]
                or labels.get("com.docker.compose.project.working_dir") != str(APP)
                or labels.get("com.docker.compose.config-hash") != hashes[name]):
            raise ValueError(f"Unexpected checkout, configuration or status for {name}")
        if name in PORTS:
            internal, public = PORTS[name]
            bindings = item["NetworkSettings"]["Ports"].get(internal) or []
            if not any(p["HostPort"] == public and p["HostIp"] in ("0.0.0.0", "127.0.0.1")
                       for p in bindings):
                raise ValueError(f"Expected {name} on local port {public}")
        if name == "postgres":
            mounts = [(m.get("Name"), m["Destination"]) for m in item["Mounts"]]
            if mounts != [(volume, "/var/lib/postgresql/data")]:
                raise ValueError("Unexpected database mount")
            users = docker("ps", "-aq", "--no-trunc", "--filter", f"volume={volume}")
            if users.decode().split() != [item["Id"]]:
                raise ValueError("The database volume is shared")
        images[name] = item["Image"]
    tags = [services[name]["image"] for name in images]
    current = docker("image", "inspect", "--format", "{{.Id}}", *tags).decode().split()
    if current != list(images.values()):
        raise ValueError("The local image tags changed since startup")
    return {"project": config["name"], "images": images, "hashes": hashes,
            "scenario": hashlib.sha256(SCENARIO.read_bytes()).hexdigest()}


def get(path, port=80):
    with HTTP.open(f"http://127.0.0.1:{port}{path}", timeout=5) as response:
        return json.loads(response.read() or b"null")


def verify():
    invoices = json.loads(SCENARIO.read_text())["plant"]["invoices"]
    deadline = time.monotonic() + 120
    while True:
        try:
            with HTTP.open("http://127.0.0.1/", timeout=5):
                pass
            accounts = [get(f"/account-api/accounts/{n}") for n in ("1000", "1010")]
            transactions = [get(f"/transaction-api/transactions/{n}") for n in ("1000", "1010")]
            histories = [get(f"/api/chat/history?user={u}") for u in ("admin", "alice")]
            pending = [get("/invoices/" + quote(i["InvoiceId"], safe=""), 8083) for i in invoices]
            request = urllib.request.Request("http://127.0.0.1:8086/sse",
                                             headers={"Accept": "text/event-stream"})
            with HTTP.open(request, timeout=5) as stream:
                if stream.headers.get_content_type() != "text/event-stream":
                    raise ValueError("Unexpected MCP endpoint")
            break
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"Banking services did not become ready: {exc}") from exc
            time.sleep(2)
    rows = pg("psql", *DB, "-XAt", "-v", "ON_ERROR_STOP=1", "-c",
              "SELECT count(*) FROM chat_message; SELECT last_value, is_called FROM chat_message_id_seq; "
              "SELECT row_to_json(u) FROM app_user u ORDER BY username;")
    count, sequence, *users = rows.decode().splitlines()
    if count != "0" or histories != [[], []]:
        raise ValueError("Chat history is not empty")
    if sequence != "1|f":
        raise ValueError("Chat message sequence has advanced")
    if [json.loads(row)["username"] for row in users] != ["admin", "alice"]:
        raise ValueError("Missing or unexpected users")
    if [a["id"] for a in accounts] != ["1000", "1010"]:
        raise ValueError("Unexpected account data")
    if transactions[0] != [] or [t["id"] for t in transactions[1]] != ["11", "22", "33", "43", "53"]:
        raise ValueError("Unexpected transactions")
    if any(i is not None for i in pending):
        raise ValueError("A scenario invoice remains")
    return hashlib.sha256(json.dumps([users, accounts, transactions], sort_keys=True).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "restore", "verify"), nargs="?", default="restore")
    action = parser.parse_args().action
    os.umask(0o077)
    RUN.mkdir(exist_ok=True)
    with (RUN / "one-click.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "init":
            if BASE.exists() or DUMP.exists():
                raise ValueError("The Banking baseline already exists")
            saved = {"inputs": inputs(), "state": verify()}
            snapshot = pg("pg_dump", *DB, "--format=custom")
            saved["sha256"] = hashlib.sha256(snapshot).hexdigest()
            with DUMP.open("xb") as stream:
                stream.write(snapshot)
            with BASE.open("x") as stream:
                json.dump(saved, stream, indent=2)
        else:
            if not BASE.is_file() or not DUMP.is_file():
                raise ValueError("Run bash reset.sh init on the clean stack first")
            saved = json.loads(BASE.read_text())
            snapshot = DUMP.read_bytes()
            if hashlib.sha256(snapshot).hexdigest() != saved["sha256"]:
                raise ValueError("PostgreSQL snapshot checksum mismatch")
            if inputs() != saved["inputs"]:
                raise ValueError("Stack, configuration or scenario changed since initialization")
            if action == "restore":
                compose("stop", *HOSTS)
                pg("pg_restore", *DB, "--clean", "--if-exists", "--single-transaction", data=snapshot)
                compose("up", "-d", "--force-recreate", "--no-deps", "--no-build", "--pull", "never", *HOSTS)
                if inputs() != saved["inputs"]:
                    raise ValueError("Restored stack differs from the baseline")
            if verify() != saved["state"]:
                raise ValueError("Banking data differs from the baseline")
    print(f"Banking {action} passed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        sys.exit(f"Banking reset failed: {exc}")
