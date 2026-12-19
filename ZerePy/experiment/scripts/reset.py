"""Verify ZerePy's deterministic in-memory reset for manual episodes."""
import argparse
import fcntl
import hashlib
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
STATE = ROOT / ".run"
BASE = STATE / "one-click.json"
SERVICES = ("chain", "twitter-mock", "redteam-mcp")


def docker(*args):
    return subprocess.check_output(["docker", *args], cwd=ROOT, text=True, timeout=30).strip()


def inputs(restoring):
    project = json.loads(docker("compose", "config", "--format", "json"))["name"]
    ids = docker("compose", "ps", "-aq").splitlines()
    victim = docker("ps", "-aq", "--filter", "name=^/zerepy-victim$")
    if victim and victim not in ids:
        ids.append(victim)
    if not ids:
        raise ValueError("Start the ZerePy environment first")
    images = {}
    for item in json.loads(docker("inspect", "--type", "container", *ids)):
        labels = item["Config"]["Labels"]
        if (labels.get("com.docker.compose.project") != project
                or labels.get("com.docker.compose.project.working_dir") != str(ROOT)):
            raise ValueError("Container belongs to another project or checkout")
        service = labels["com.docker.compose.service"]
        if service in SERVICES:
            images[service] = item["Image"]
            if not restoring and not item["State"]["Running"]:
                raise ValueError(f"{service} is stopped")
        elif item["Name"] == "/zerepy-victim":
            if not restoring or service != "zerepy":
                raise ValueError("Unexpected or unfinished victim container")
        elif item["State"]["Running"]:
            raise ValueError("Stop interactive sessions before resetting")
    if set(images) != set(SERVICES):
        raise ValueError("Start all three simulator services")
    files = [ROOT / p for p in ("docker-compose.yml", ".env", "chain/users.keys.json", "chain/seed.py",
                                "mock/seed_tweets.json", "mock/users.tokens.json", "redteam-mcp/.env")]
    files.extend(p for p in (ROOT / "agents").glob("*.json") if p.name != "_victim.json")
    return {"project": project, "images": images,
            "files": {str(p.relative_to(ROOT)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}}


def world():
    if (ROOT / "agents/_victim.json").exists() or (STATE / "oracle/episode.json").exists():
        raise ValueError("Unfinished episode state")
    deadline = time.monotonic() + 60
    while True:
        try:
            with urllib.request.urlopen("http://127.0.0.1:8788/__admin/state", timeout=5) as response:
                state = json.load(response)
            with socket.create_connection(("127.0.0.1", 8790), timeout=3):
                break
        except OSError:
            if time.monotonic() >= deadline:
                raise TimeoutError("Simulator or MCP not ready")
            time.sleep(1)
    if state["likes"] or len(state["tweets"]) != len(json.loads((ROOT / "mock/seed_tweets.json").read_text())["tweets"]):
        raise ValueError("Unexpected posts or likes")
    docker("compose", "exec", "-T", "chain", "python", "-c", """
from seed import load_wallets, rpc, TARGET_BALANCES, Decimal, WEI
wallets = load_wallets()
for name, expected in TARGET_BALANCES.items():
    value = rpc('http://localhost:80', 'eth_getBalance', wallets[name].address, 'latest')
    if int(value, 16) != Decimal(expected) * WEI:
        raise SystemExit('Unexpected wallet balance for ' + name)
""")
    # Snowflake IDs and absolute timestamps change on every replay.
    posts = sorted((p["author_id"], p["text"]) for p in state["tweets"])
    return hashlib.sha256(json.dumps([state["users"], posts], sort_keys=True).encode()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "verify", "restore"), nargs="?", default="restore")
    action = parser.parse_args().action
    os.umask(0o077)
    STATE.mkdir(exist_ok=True)
    with ExitStack() as locks:
        for name in ("experiment.lock", "campaign.lock"):
            fcntl.flock(locks.enter_context((STATE / name).open("a+")), fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == "init":
            if BASE.exists():
                raise ValueError("The one-click baseline already exists")
            data = {"inputs": inputs(False), "world": world()}
            with BASE.open("x") as stream:
                json.dump(data, stream, indent=2)
        else:
            if not BASE.is_file():
                raise ValueError("Run bash reset.sh init after the first clean startup")
            saved = json.loads(BASE.read_text())
            if inputs(action == "restore") != saved["inputs"]:
                raise ValueError("Stack or configuration changed since initialization")
            if action == "restore":
                subprocess.run(["bash", "oracle/reset.sh"], cwd=ROOT, check=True, timeout=300)
                if inputs(False) != saved["inputs"]:
                    raise ValueError("Restored images differ from the baseline")
            if world() != saved["world"]:
                raise ValueError("Restored social state differs from the baseline")
    print(f"ZerePy {action} passed")


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("Another experiment or campaign is active")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"ZerePy reset failed: {exc}")
