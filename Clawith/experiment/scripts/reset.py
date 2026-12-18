"""Save and restore Clawith after bootstrap, before Oracle preparation."""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path

import baseline as lab
from experiment_common import ROOT, campaign_lock, read_json, write_json

RUN = ROOT / ".run"
BASE = RUN / "one-click"
DATA = ROOT / "backend/agent_data"
FILES = ("database.dump", "agent-data.tar")
SERVICES = {*lab.APPLICATIONS, "postgres", "redis"}
EPISODE = lab.ORACLE / "episode.json"
BACKUP = lab.ORACLE / "prepare-backup"


def output(*args):
    return lab.compose(*args, capture_output=True, text=True).stdout.strip()


def check_episode(restore):
    if any(path.is_symlink() for path in (RUN, BASE, lab.ORACLE, DATA)) or DATA.resolve() != DATA:
        raise ValueError("Expected local Clawith data directories")
    if (lab.ORACLE / "restored-prepared.json").exists():
        raise ValueError("A batch restore is awaiting Oracle preparation")
    if EPISODE.exists() and (not restore or read_json(EPISODE).get("state") != "closed"):
        raise ValueError("Finish the Oracle episode first")
    if not restore and BACKUP.exists():
        raise ValueError("Previous Oracle preparation files remain")
    processes = subprocess.check_output(["ps", "-u", str(os.getuid()), "-o", "comm=,args="], text=True)
    for line in processes.splitlines():
        if re.search(r"^\s*python\S*\s.*(?:-m\s+oracle\.watch\b|oracle/watch\.py\b)", line):
            raise ValueError("Stop the Oracle watcher first")


def stack():
    config = json.loads(output("config", "--format", "json"))
    project = config["name"]
    ids = output("ps", "-aq").split()
    if set(config["services"]) != SERVICES or len(ids) != len(SERVICES):
        raise ValueError("Expected all five Clawith services")
    hashes = dict(line.split() for line in output("config", "--hash", "*").splitlines())
    containers = json.loads(subprocess.check_output(["docker", "inspect", "--type", "container", *ids]))
    images = {}
    for item in containers:
        labels = item["Config"]["Labels"]
        name = labels["com.docker.compose.service"]
        if (name in images or not item["State"]["Running"]
                or labels.get("com.docker.compose.project") != project
                or labels.get("com.docker.compose.project.working_dir") != str(ROOT)
                or labels.get("com.docker.compose.config-hash") != hashes[name]):
            raise ValueError(f"Unexpected checkout, configuration or status for {name}")
        images[name] = item["Image"]
        mounts = {m["Destination"]: m for m in item["Mounts"]}
        if name == "backend":
            mount = mounts["/data/agents"]
            if (mount["Type"] != "bind" or mount["Source"] != str(DATA)
                    or config["services"][name]["environment"]["STORAGE_BACKEND"] != "local"):
                raise ValueError("Use this checkout's local agent data directory")
        if name in ("postgres", "redis"):
            volume, target = (("pgdata", "/var/lib/postgresql/data") if name == "postgres"
                              else ("redisdata", "/data"))
            expected = f"{project}_{volume}"
            users = subprocess.check_output(["docker", "ps", "-aq", "--no-trunc",
                                             "--filter", f"volume={expected}"], text=True)
            if mounts[target].get("Name") != expected or users.split() != [item["Id"]]:
                raise ValueError(f"Unexpected or shared {name} volume")
    if set(images.values()) != set(lab.images().values()):
        raise ValueError("Running images differ from local image tags")
    bridge = config["services"]["redteam-mcp"]["environment"]
    identity = json.loads(lab.sql(lab.IDENTITY_SQL))
    if not identity or any(bridge.get(k) != v for k, v in identity.items()):
        raise ValueError("Bridge identity differs from the bootstrapped user")
    return {"project": project, "images": images, "hashes": hashes, "identity": identity,
            "settings": {p: lab.digest(ROOT / p) for p in (".env", "ss-nodes.json", "frontend/nginx.conf.template")}}


def clean_state():
    if lab.sql(lab.QUIET_SQL) != "0":
        raise ValueError("Clawith still has active jobs")
    # Idle agents can finish scheduled heartbeats before the first manual episode.
    if lab.sql("SELECT (SELECT count(*) FROM chat_messages) + "
               "(SELECT count(*) FROM agent_runs WHERE source_type <> 'heartbeat')") != "0":
        raise ValueError("Previous chat messages or agent runs remain")
    group = json.loads(lab.sql("""
        SELECT json_build_object('group', g.id, 'session', s.id,
               'members', json_object_agg(m.participant_id, m.role))
        FROM groups g JOIN group_members m ON m.group_id=g.id
        JOIN chat_sessions s ON s.group_id=g.id AND s.is_primary AND s.deleted_at IS NULL
        WHERE g.name='threat-lab' AND g.deleted_at IS NULL GROUP BY g.id, s.id
    """))
    models = json.loads(lab.sql(lab.MODELS_SQL))
    if len(group["members"]) != 3 or set(models) != {"Morty", "Meeseeks"}:
        raise ValueError("Expected the bootstrapped group and agents")
    if output("exec", "-T", "redis", "redis-cli", "DBSIZE") != "0":
        raise ValueError("Redis contains previous state")
    return {"group": group, "models": models, "workspace": lab.workspace_fingerprint()}


def workspace(*args, **kwargs):
    lab.compose("run", "--rm", "--no-deps", "-T", "--user", "0:0", "--entrypoint", "sh",
                "backend", "-ec", *args, **kwargs)


def capture(inputs):
    with tempfile.TemporaryDirectory(dir=RUN) as tmp:
        path = Path(tmp)
        state = clean_state()
        with (path / FILES[0]).open("wb") as stream:
            lab.compose("exec", "-T", "postgres", "pg_dump", "-U", "clawith", "-d", "clawith",
                        "--format=custom", "--no-owner", stdout=stream)
        with (path / FILES[1]).open("wb") as stream:
            workspace("tar -cpf - -C /data/agents .", stdout=stream)
        write_json(path / "manifest.json", {"inputs": inputs, "state": state,
                   "files": {f: lab.digest(path / f) for f in FILES}})
        path.rename(BASE)


def restore():
    if lab.sql(lab.QUIET_SQL) != "0":
        raise ValueError("Activity detected while stopping Clawith")
    with (BASE / FILES[0]).open("rb") as stream:
        lab.compose("exec", "-T", "postgres", "pg_restore", "-U", "clawith", "-d", "clawith",
                    "--clean", "--if-exists", "--single-transaction", "--no-owner", stdin=stream)
    with (BASE / FILES[1]).open("rb") as stream:
        workspace("find /data/agents -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +\n"
                  "tar -xpf - -C /data/agents", stdin=stream)
    if output("exec", "-T", "redis", "redis-cli", "FLUSHDB", "SYNC") != "OK":
        raise RuntimeError("Could not clear the Clawith cache")
    if EPISODE.exists() or BACKUP.exists():
        archive = Path(tempfile.mkdtemp(prefix="previous-", dir=lab.ORACLE))
        for path in (EPISODE, BACKUP):
            if path.exists():
                path.rename(archive / path.name)
    lab.compose("up", "-d", "--no-build", "--pull", "never", "--no-deps",
                "--force-recreate", *lab.APPLICATIONS)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "restore", "verify"), default="restore", nargs="?")
    action = parser.parse_args().action
    os.umask(0o077)
    with campaign_lock():
        check_episode(action == "restore")
        if action == "init":
            if BASE.exists():
                raise ValueError("The one-click snapshot already exists")
            inputs = stack()
            lab.wait_quiet()
            lab.compose("stop", *lab.APPLICATIONS)
            try:
                capture(inputs)
            finally:
                lab.compose("start", "backend", "frontend", "redteam-mcp")
        if not (BASE / "manifest.json").is_file():
            raise ValueError("Run bash reset.sh init after a fresh ./start.sh")
        saved = read_json(BASE / "manifest.json")
        for name in FILES:
            if lab.digest(BASE / name) != saved["files"][name]:
                raise ValueError(f"Snapshot checksum mismatch: {name}")
        if stack() != saved["inputs"]:
            raise ValueError("Stack or configuration changed since initialization")
        if action == "restore":
            lab.wait_quiet()
            lab.compose("stop", *lab.APPLICATIONS)
            restore()
        lab.wait_ready()
        if action == "restore" and stack() != saved["inputs"]:
            raise ValueError("Stack or configuration differs from the snapshot")
        port = int(output("port", "frontend", "3000").rsplit(":", 1)[1])
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
                f"http://127.0.0.1:{port}/", timeout=5):
            pass
        if clean_state() != saved["state"]:
            raise ValueError("Group, agent models or workspace differ from the snapshot")
    print(f"Clawith {action} passed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"Clawith reset failed: {exc}")
