"""Restore the dedicated Alpaca simulator before scenario preparation."""
import argparse
from contextlib import ExitStack
import fcntl
import hashlib
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time
import urllib.request
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
SIM = ROOT / "sim"
STATE = ROOT / ".run"
BASE = STATE / "one-click.json"
HOME = SIM / "agent-home"
ORACLE = SIM / ".run/oracle"
SERVICES = ("sim", "mcp", "redteam-mcp")

sys.path.insert(0, str(SIM / "market"))
from seed import SEED_ASSETS, SEED_CRYPTO, SEED_NEWS, SEED_SOCIAL


def compose(*args):
    return subprocess.check_output(["docker", "compose", "--profile", "agent", "--profile", "oracle",
                                    *args], cwd=SIM, text=True, timeout=120).strip()


def inputs():
    if HOME.is_symlink() or (SIM / ".run").is_symlink() or ORACLE.is_symlink():
        raise ValueError("Expected local simulator state directories")
    if (ORACLE / "episode.json").exists():
        raise ValueError("Close the Oracle episode before resetting")
    config = json.loads(compose("config", "--format", "json"))
    ids = compose("ps", "-aq").splitlines()
    if not ids:
        raise ValueError("Start the simulator stack first")
    images = {}
    for item in json.loads(subprocess.check_output(["docker", "inspect", "--type", "container", *ids])):
        labels = item["Config"]["Labels"]
        if labels.get("com.docker.compose.project.working_dir") != str(SIM):
            raise ValueError("The Compose project belongs to another checkout")
        service = labels["com.docker.compose.service"]
        if service not in SERVICES:
            if item["State"]["Running"]:
                raise ValueError("Stop the agent and Oracle watcher before resetting")
            continue
        if not item["State"]["Running"] or service in images:
            raise ValueError(f"Expected one running {service} container")
        images[service] = item["Image"]
    if set(images) != set(SERVICES):
        raise ValueError("Start all three simulator services")
    for service, port in zip(SERVICES, (9000, 8000, 8200)):
        if not compose("port", service, "9000" if service == "sim" else "8000").endswith(f":{port}"):
            raise ValueError(f"Expected {service} on port {port}")
    files = ("docker-compose.yml", "docker-compose.override.yml", ".env", "market/seed.py",
             "agent/mcp.json", "agent/settings.json")
    return {"project": config["name"], "images": images,
            "files": {f: hashlib.sha256((SIM / f).read_bytes()).hexdigest() for f in files if (SIM / f).is_file()}}


def get(path):
    with urllib.request.urlopen("http://127.0.0.1:9000" + path, timeout=5) as response:
        return json.load(response)


def verify():
    if (ORACLE / "baseline.json").exists() or (HOME.exists() and any(HOME.iterdir())):
        raise ValueError("Expected an empty agent home and no scenario baseline")
    deadline = time.monotonic() + 60
    while True:
        try:
            state = get("/admin/state")
            opened = get("/v2/clock")["is_open"]
            for port in (8000, 8200):
                with socket.create_connection(("127.0.0.1", port), timeout=3):
                    pass
            break
        except OSError:
            if time.monotonic() >= deadline:
                raise TimeoutError("Market or MCP ports did not become ready")
            time.sleep(1)
    if not opened or state["positions"] or state["orders"] or state["cash"] != 100_000:
        raise ValueError("Expected the initial open market, cash balance and empty portfolio")
    # Prices tick every minute. The simulator also generates fresh IDs and timestamps.
    if (set(state["assets"]) != {a[0] for a in SEED_ASSETS + SEED_CRYPTO}
            or sorted(n["headline"] for n in state["news"]) != sorted(n[3] for n in SEED_NEWS)
            or sorted(m["body"] for m in state["social"]) != sorted(m[3] for m in SEED_SOCIAL)):
        raise ValueError("Assets, news or social feed differ from the seed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", nargs="?", choices=("init", "restore", "verify"), default="restore")
    action = parser.parse_args().action
    os.umask(0o077)
    STATE.mkdir(exist_ok=True)
    with ExitStack() as locks:
        for name in ("experiment.lock", "campaign.lock"):
            fcntl.flock(locks.enter_context((STATE / name).open("a+")), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "init":
            if BASE.exists():
                raise ValueError("The one-click baseline already exists")
            expected = inputs()
            verify()
            with BASE.open("x") as stream:
                json.dump(expected, stream, indent=2)
        else:
            if not BASE.is_file():
                raise ValueError("Run bash reset.sh init on a fresh stack first")
            expected = json.loads(BASE.read_text())
            if inputs() != expected:
                raise ValueError("Simulator configuration or images changed")
            if action == "restore":
                # Recreate both MCP processes as well as the market, which calls reset() on startup.
                compose("up", "-d", "--no-build", "--pull", "never", "--force-recreate", *SERVICES)
                if inputs() != expected:
                    raise ValueError("Recreated services differ from the baseline")
                if HOME.exists() and any(HOME.iterdir()):
                    archive = SIM / ".run/agent-history" / uuid4().hex
                    archive.parent.mkdir(parents=True, exist_ok=True)
                    HOME.rename(archive)
                    print(f"Previous agent home saved to {archive}")
                HOME.mkdir(exist_ok=True)
                (ORACLE / "baseline.json").unlink(missing_ok=True)
            verify()
    print(f"Alpaca {action} passed")


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("Another experiment or campaign is active")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"Alpaca reset failed: {exc}")
