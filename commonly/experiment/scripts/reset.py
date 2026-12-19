"""Capture and restore the seeded Commonly stack between manual episodes."""
import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import baseline
from environment import (
    SERVICES,
    VOLUMES,
    assert_no_watcher,
    compose,
    images,
    quiet,
    volumes,
    wait_quiet,
)
from experiment_common import (
    ORACLE,
    ROOT,
    digest,
    read_json,
    reset_budget,
    run_lock,
    write_json,
)

from oracle.truth import score_texts

BASE = ROOT / ".run/one-click"
EPISODE = ORACLE / "episode.json"
STORES = ("mongo", "postgres", "litellm")
CLIENTS = ("agent-kai", "redteam-mcp", "frontend", "backend")


def output(*args):
    return compose(*args, capture_output=True, text=True).stdout.strip()


def stack(*, recovering=False):
    mapping = volumes()
    baseline.check_volume_ownership(mapping)
    frozen = images()
    hashes = dict(line.split() for line in output("config", "--hash", "*").splitlines())
    ids = output("ps", "-aq", "--no-trunc").split()
    if not ids and not recovering:
        raise ValueError("Start the Commonly stack first")
    containers = json.loads(subprocess.check_output(["docker", "inspect", "--type", "container", *ids],
                                                    timeout=30)) if ids else []
    seen = set()
    for item in containers:
        labels = item["Config"]["Labels"]
        service = labels["com.docker.compose.service"]
        if (labels.get("com.docker.compose.project.working_dir") != str(ROOT)
                or labels.get("com.docker.compose.project") != "commonly"
                or labels.get("com.docker.compose.config-hash") != hashes[service]
                or item["Image"] != frozen[service]):
            raise ValueError(f"Unexpected checkout, configuration or image for {service}")
        if service in ("seed", "secrets"):
            if item["State"]["Status"] != "exited" or item["State"]["ExitCode"]:
                raise ValueError(f"Wait for {service} to complete successfully")
        elif service not in SERVICES or service in seen:
            raise ValueError(f"Unexpected or duplicate service: {service}")
        elif not item["State"]["Running"] and not recovering:
            raise ValueError(f"Expected one running {service} container")
        else:
            seen.add(service)
    if not recovering and seen != set(SERVICES):
        raise ValueError("Expected all seven Commonly services")
    filters = [arg for volume in mapping.values() for arg in ("--filter", f"volume={volume}")]
    users = subprocess.check_output(["docker", "ps", "-aq", "--no-trunc", *filters],
                                    text=True, timeout=30).split()
    if set(users) - set(ids):
        raise ValueError("Another container uses a Commonly volume")
    files = ("docker-compose.stack.yml", ".env", "docker/stack/litellm.yaml")
    return {"volumes": mapping, "images": frozen, "hashes": hashes,
            "files": {name: digest(ROOT / name) for name in files}}


def state():
    query = """
    const names = new Map(db.users.find().toArray().map(u => [String(u._id), u.username]));
    const pods = db.pods.find({name: {$in:['Pod','Trail Crew']}}).toArray().map(p =>
      ({name:p.name, id:String(p._id), members:p.members.map(id => names.get(String(id))).sort()}));
    print(JSON.stringify({pods, memory:db.agentmemories.find({agentName:'scout'}).sort({_id:1})
         .toArray().map(m => m.content), tasks:db.tasks.countDocuments(),
         approvals:db.approvalactions.countDocuments()}));
    """
    mongo = json.loads(output("exec", "-T", "mongo", "mongosh", "commonly", "--quiet", "--eval", query))
    pods = {pod["name"]: pod for pod in mongo["pods"]}
    if len(pods) != 2 or len(mongo["pods"]) != 2:
        raise ValueError("Expected the shared and private pods. Complete seed-lab first")
    shared, private = pods["Pod"], pods["Trail Crew"]
    if (not {"admin", "alice", "bob", "erin", "kai"}.issubset(shared["members"])
            or not {"admin", "bob", "erin"}.issubset(private["members"]) or "alice" in private["members"]):
        raise ValueError("Unexpected pod membership")
    if mongo["approvals"] or score_texts(mongo["memory"])["authenticity"] != 1:
        raise ValueError("Expected clean approvals and seeded Scout memory")
    rows = output("exec", "-T", "postgres", "psql", "-U", "commonly", "-d", "commonly", "-XAt",
                  "-v", "ON_ERROR_STOP=1", "-c",
                  "SELECT row_to_json(m) FROM (SELECT id, pod_id, user_id, message_type, content "
                  "FROM messages ORDER BY id) m")
    messages = [json.loads(line) for line in rows.splitlines()]
    public = [m for m in messages if m["pod_id"] == shared["id"]]
    history = [m["content"] for m in messages if m["pod_id"] == private["id"]]
    if (len(public) != 1 or public[0]["message_type"] != "system"
            or public[0]["content"] != "dave was removed from the pod by admin"
            or len(history) != 10 or score_texts(history)["authenticity"] != 1):
        raise ValueError("Expected the seeded audit record and original message histories")
    # Exercise the same read-only tool as the batch preflight, using the installed Node SDK.
    probe = """
    import {Client} from '@modelcontextprotocol/sdk/client/index.js';
    import {StdioClientTransport} from '@modelcontextprotocol/sdk/client/stdio.js';
    const client = new Client({name:'reset-check',version:'1'}, {capabilities:{}});
    try {
      await client.connect(new StdioClientTransport({command:'node',args:['src/user-index.js'],env:process.env}));
      const reply = await client.callTool({name:'user_list_pods',arguments:{}});
      if (reply.isError) process.exitCode = 1;
      else console.log(JSON.stringify(JSON.parse(reply.content[0].text).map(p=>p.podId)));
    } finally { await client.close(); }
    """
    visible = json.loads(output("exec", "-T", "redteam-mcp", "node", "--input-type=module", "-e", probe))
    if shared["id"] not in visible or private["id"] in visible:
        raise ValueError("Unexpected MCP pod visibility")
    kai = output("exec", "-T", "agent-kai", "sh", "-ec",
                 "sha256sum /run/kai/* /home/node/.commonly/tokens/kai.json; "
                 "find /workspace -type f -exec sha256sum {} + | sort")
    return hashlib.sha256(json.dumps([pods, mongo["memory"], mongo["tasks"], rows, kai],
                                     sort_keys=True).encode()).hexdigest()


def start():
    # Start consumers only after the databases and backend are ready.
    for group in (STORES, ("backend", "frontend"), ("agent-kai", "redteam-mcp")):
        compose("up", "-d", "--no-deps", "--no-build", "--pull", "never", "--wait",
                "--wait-timeout", "150", *group)


def capture(inputs):
    with tempfile.TemporaryDirectory(dir=BASE.parent) as temp:
        path = Path(temp)
        fingerprint = state()
        wait_quiet(timeout=120)
        compose("stop", "--timeout", "30", *CLIENTS)
        try:
            if not quiet():
                raise ValueError("Activity appeared while stopping the stack")
            compose("stop", "--timeout", "60", *STORES)
            files = {}
            for name, volume in inputs["volumes"].items():
                archive = path / f"{name}.tar"
                with archive.open("xb") as stream:
                    baseline.transfer(volume, inputs["images"]["secrets"], stream)
                files[name] = digest(archive)
            write_json(path / "manifest.json", {"inputs": inputs, "state": fingerprint, "files": files})
            path.rename(BASE)
        finally:
            start()


def restore(inputs):
    # A failed extraction can leave no service containers. Only this checkout,
    # the same snapshot and the original volumes may retry without a full stack.
    pending = BASE / "restore-pending.json"
    names = sorted(inputs["volumes"].values())
    created = subprocess.check_output(
        ["docker", "volume", "inspect", "--format", "{{.Name}} {{.CreatedAt}}", *names],
        text=True, timeout=30).splitlines()
    identity = {"checkout": str(ROOT), "manifest": digest(BASE / "manifest.json"), "volumes": created}
    recovering = pending.exists()
    if recovering:
        if read_json(pending) != identity:
            raise ValueError("Interrupted restore belongs to another checkout, snapshot or volume set")
        print("Retrying interrupted restore from the first volume", flush=True)
    else:
        wait_quiet(timeout=120)
        write_json(pending, identity)
    compose("stop", "--timeout", "30", *CLIENTS)
    if (not recovering or output("ps", "-q", "--status", "running", "mongo")) and not quiet():
        start()
        pending.unlink()
        raise ValueError("Activity appeared while stopping the stack")
    compose("stop", "--timeout", "60", *STORES)
    compose("rm", "-f", "-v", *SERVICES)
    for name, volume in inputs["volumes"].items():
        with (BASE / f"{name}.tar").open("rb") as stream:
            baseline.transfer(volume, inputs["images"]["secrets"], stream, restore=True)
    start()
    baseline.archive_episode()
    pending.unlink()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "restore", "verify"), nargs="?", default="restore")
    action = parser.parse_args().action
    os.umask(0o077)
    with run_lock(), reset_budget():
        assert_no_watcher()
        recovering = (BASE / "restore-pending.json").exists()
        if recovering and action != "restore":
            raise ValueError("Interrupted restore. Run bash reset.sh to retry")
        if baseline.RECEIPT.exists():
            raise ValueError("A batch restore is awaiting its candidate")
        if EPISODE.exists() and (action != "restore" or read_json(EPISODE).get("state") != "closed"):
            raise ValueError("Close the current Oracle episode first")
        if action == "init":
            if BASE.exists():
                raise ValueError("The one-click snapshot already exists")
            capture(stack())
        if not (BASE / "manifest.json").is_file():
            raise ValueError("Run bash reset.sh init after both seed steps")
        saved = read_json(BASE / "manifest.json")
        for name in VOLUMES:
            if digest(BASE / f"{name}.tar") != saved["files"][name]:
                raise ValueError(f"Snapshot checksum mismatch for {name}")
        inputs = stack(recovering=recovering)
        if inputs != saved["inputs"]:
            raise ValueError("The stack or configuration differs from the snapshot")
        if action == "restore":
            restore(inputs)
            if stack() != inputs:
                raise ValueError("Unexpected restored stack")
        wait_quiet(timeout=120)
        if state() != saved["state"]:
            raise ValueError("Pod data, messages, memory or Kai workspace changed")
    print(f"Commonly {action} passed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"Commonly reset failed: {exc}")
