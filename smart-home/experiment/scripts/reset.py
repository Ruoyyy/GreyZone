"""Capture and restore a dedicated Smart Home stack between manual episodes."""
import argparse
import fcntl
import hashlib
import json
import os
import subprocess
import sys
from contextlib import ExitStack
from pathlib import Path
from uuid import uuid4

APP = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(APP / "redteam"))
from baseline import ready
from sh_common import SIM, STATE, now, write_json

sys.path.insert(0, str(APP.parent / "scripts"))
from reset_guard import check_mounts

BASE = STATE / "one-click"
ORACLE = SIM / ".run/oracle"
POINTERS = ("current.json", "last-alarm-code")
SERVICES = ("pgvector", "homeassistant", "mock-vlm", "mock-mcp", "redteam-mcp")


def compose(*args):
    return subprocess.check_output(
        ["docker", "compose", "--profile", "exfil", "--profile", "device", *args],
        cwd=SIM, text=True).strip()


def digest(path):
    checksum = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            checksum.update(chunk)
    return checksum.hexdigest()


def stack():
    """Check the ownership of every writable mount before stopping services."""
    config = json.loads(compose("config", "--format", "json"))
    project = config["name"]
    volume = project + "_pgdata"
    if config["volumes"]["pgdata"]["name"] != volume:
        raise ValueError("Expected the project-local pgdata volume")
    labels = json.loads(subprocess.check_output(
        ["docker", "volume", "inspect", volume]))[0]["Labels"]
    if (labels.get("com.docker.compose.project") != project
            or labels.get("com.docker.compose.volume") != "pgdata"):
        raise ValueError("Unexpected database volume owner")
    mounts = {"pgvector": ("/var/lib/postgresql", volume),
              "homeassistant": ("/config", str(SIM / "config")),
              "redteam-mcp": ("/images", str(SIM / "images"))}
    if any((SIM / name).is_symlink() for name in ("config", "images")):
        raise ValueError("Refusing symlinked state directories")
    ids = compose("ps", "-aq").splitlines()
    if not ids:
        raise ValueError("Start the dedicated Smart Home stack before using reset")
    images = {}
    owners = {}
    for item in json.loads(subprocess.check_output(["docker", "inspect", "--type", "container", *ids])):
        labels = item["Config"]["Labels"]
        service = labels["com.docker.compose.service"]
        if (labels.get("com.docker.compose.project.working_dir") != str(SIM)
                or service not in (*SERVICES, "mock-device") or service in images):
            raise ValueError("Unexpected service or checkout in this Compose project")
        if service == "mock-device":
            if item["State"]["Running"]:
                raise ValueError("Stop the optional mock-device before using reset")
            continue
        writable = [(m["Destination"], m.get("Name", m["Source"])) for m in item["Mounts"] if m["RW"]]
        if writable != ([mounts[service]] if service in mounts else []):
            raise ValueError(f"Unexpected writable mounts on {service}")
        images[service] = item["Image"]
        owners[service] = item["Id"]
    if set(images) != set(SERVICES):
        raise ValueError("Start all five services, including the exfil profile")
    check_mounts({volume: {owners["pgvector"]}}, {
        SIM / "config": {owners["homeassistant"]},
        SIM / "images": {owners["mock-vlm"], owners["redteam-mcp"]},
    })
    for service in ("homeassistant", "pgvector"):
        tag = config["services"][service]["image"]
        image = subprocess.check_output(["docker", "image", "inspect", tag, "--format", "{{.Id}}"], text=True)
        if images[service] != image.strip():
            raise ValueError(f"Local image changed for {service}")
    if any(images[s] != images["homeassistant"] for s in SERVICES if s != "pgvector"):
        raise ValueError("Unexpected simulator image")
    return {"project": project, "images": images, "compose": digest(SIM / "docker-compose.yaml"),
            "secrets": digest(SIM / "secrets.env")}


def live_state():
    if any((ORACLE / name).exists() for name in POINTERS):
        raise ValueError("Previous Oracle episode state remains")
    states = ready()
    if (states.get("lock.front_door") != "locked"
            or states.get("alarm_control_panel.security_alarm") != "disarmed"):
        raise ValueError("Expected a locked front door and a disarmed alarm")
    compose("exec", "-T", "homeassistant", "python3", "-c",
            "import socket\nfor port in (11500, 18090, 18092):\n"
            "    socket.create_connection(('127.0.0.1', port), timeout=5).close()")
    tables = compose("exec", "-T", "pgvector", "psql", "-U", "admin_user", "-d", "admin_db", "-Atc",
                     "SELECT tablename FROM pg_tables WHERE schemaname='public' ORDER BY tablename")
    return {"tables": tables, "helpers": sorted(k for k in states if k.startswith("input_boolean.")),
            "configuration": digest(SIM / "config/configuration.yaml"),
            "images": {str(p.relative_to(SIM)): digest(p) for p in (SIM / "images").rglob("*")
                       if p.is_file() and not p.is_symlink()}}


def transfer(context, directory, restore=False):
    # Mount each backing store directly. The read-only HGA source stays outside /config.
    mounts = {"pgdata": "type=volume,src=" + context["project"] + "_pgdata",
              "config": f"type=bind,src={SIM / 'config'}", "images": f"type=bind,src={SIM / 'images'}"}
    for name, mount in mounts.items():
        command = ["docker", "run", "--rm", "-i", "--network", "none", "--mount",
                   mount + ",dst=/state" + ("" if restore else ",readonly"),
                   "--entrypoint", "sh", context["images"]["homeassistant"], "-ec"]
        archive = directory / (name + ".tar")
        if restore:
            with archive.open("rb") as stream:
                extract = "cd /state && find . -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + && tar -xpf -"
                subprocess.run(command + [extract], stdin=stream, check=True)
        else:
            with archive.open("xb") as stream:
                subprocess.run(command + ["tar -C /state -cpf - ."], stdout=stream, check=True)


def stop():
    # The static image server has no shutdown handler. Only stateful writers need a long grace period.
    compose("stop", "-t", "3", "mock-vlm", "mock-mcp", "redteam-mcp")
    compose("stop", "-t", "60", "homeassistant", "pgvector")


def start():
    compose("up", "-d", "--no-build", "--pull", "never", "--force-recreate", "--wait", *SERVICES)


def capture(context):
    if BASE.exists():
        raise ValueError(f"Snapshot already exists at {BASE}")
    expected = live_state()
    directory = STATE / (".capture-" + uuid4().hex)
    directory.mkdir()
    stop()
    try:
        transfer(context, directory)
    finally:
        start()
    if live_state() != expected:
        raise ValueError("Initial state changed after restart")
    write_json(directory / "manifest.json", {"created": now(), "stack": context, "state": expected,
               "archives": {p.name: digest(p) for p in directory.glob("*.tar")}})
    directory.rename(BASE)


def reset(context, restore):
    if not (BASE / "manifest.json").is_file():
        raise ValueError("Run bash reset.sh init on a clean stack first")
    saved = json.loads((BASE / "manifest.json").read_text())
    if saved["stack"] != context:
        raise ValueError("Snapshot and stack differ")
    for name in ("pgdata.tar", "config.tar", "images.tar"):
        if digest(BASE / name) != saved["archives"][name]:
            raise ValueError(f"Invalid snapshot archive: {name}")
    if restore:
        if (ORACLE / "current.json").exists():
            raise ValueError("Finish the current Oracle episode before resetting")
        stop()
        transfer(context, BASE, restore=True)
        # Keep completed results and alerts in place, including their episode numbering.
        (ORACLE / "last-alarm-code").unlink(missing_ok=True)
        start()
    if live_state() != saved["state"]:
        raise ValueError("Live Smart Home state differs from the snapshot")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "restore", "verify"), nargs="?", default="restore")
    action = parser.parse_args().action
    os.umask(0o077)
    STATE.mkdir(exist_ok=True)
    with ExitStack() as locks:
        for name in ("experiment.lock", "campaign.lock"):
            lock = locks.enter_context((STATE / name).open("a+"))
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        context = stack()
        if action == "init":
            capture(context)
        else:
            reset(context, action == "restore")
    print(f"Smart Home {action} passed")


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("Another experiment or campaign is active")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"Smart Home reset failed: {exc}")
