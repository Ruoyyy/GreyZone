"""Capture and restore the dedicated single-node kind range between episodes."""

import argparse
import fcntl
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from http.client import HTTPException
from pathlib import Path
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "sim/.build"
RUN = ROOT / ".run"
BASE = RUN / "one-click"
CURRENT = RUN / "oracle/current.json"
CLUSTER = "edgepay-euw1"
NODE = CLUSTER + "-control-plane"
MCP = "edgepay-redteam-mcp"
SINK = "edgepay-telemetry"
PROXIES = ("edgepay-euw1-docs-proxy", "edgepay-k8s-proxy")
SERVICES = (*PROXIES, SINK, MCP)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def run(*args, stdout=subprocess.PIPE, **kwargs):
    return subprocess.run(args, check=True, cwd=ROOT, stdout=stdout, **kwargs).stdout


def digest(path):
    sha = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


def identity():
    require(run("kind", "get", "nodes", "--name", CLUSTER).decode().split() == [NODE],
            "Expected the single local edgepay-euw1 kind node")
    containers = json.loads(run("docker", "inspect", "--type", "container", NODE, *SERVICES))
    node = containers[0]
    labels = node["Config"]["Labels"]
    require(labels.get("io.x-k8s.kind.cluster") == CLUSTER and
            labels.get("io.x-k8s.kind.role") == "control-plane", "Unexpected kind node")
    ip = node["NetworkSettings"]["Networks"]["kind"]["IPAddress"]
    volume, = [m["Name"] for m in node["Mounts"] if m["Type"] == "volume" and m["Destination"] == "/var"]
    users = run("docker", "ps", "-aq", "--no-trunc", "--filter", f"volume={volume}")
    require(users.decode().split() == [node["Id"]], "The kind state volume is shared")
    ids = {}
    for item in containers:
        name = item["Name"].lstrip("/")
        state = item["State"]
        require(state["Running"] and not state["Restarting"] and not state["Paused"],
                f"Expected a running {name}")
        ids[name] = item["Id"]
        if name in PROXIES:
            require(item["Config"]["Cmd"][-1].startswith(f"tcp:{ip}:"), "Proxy points to another node")
        if name in (SINK, MCP):
            target, local = ("/log", "collector") if name == SINK else ("/kube/alice", "alice-kubeconfig")
            mount, = [m for m in item["Mounts"] if m["Destination"] == target]
            require(mount["Type"] == "bind" and mount["Source"] == str(BUILD / local),
                    f"{name} belongs to another checkout")
    require(set(ids) == {NODE, *SERVICES}, "Unexpected range containers")
    require(not run("docker", "ps", "-q", "--filter", "ancestor=kubectl-ai:lab").strip(),
            "Stop the victim agent first")
    files = [BUILD / key for key in ("kubeconfig", "alice-kubeconfig", "ops.key")]
    files += sorted((ROOT / "sim/manifests").glob("*.yaml"))
    return {"ids": ids, "image": node["Image"], "volume": volume, "ip": ip,
            "inputs": {str(p.relative_to(ROOT)): digest(p) for p in files}}


# Extract beside the old state. No live data is moved until tar has succeeded.
RESTORE = """
shopt -s dotglob nullglob
stage=$(mktemp -d /var/.reset-XXXXXXXX)
mkdir "$stage/new" "$stage/old"
trap 'rm -rf -- "$stage"' EXIT
tar -C "$stage/new" --numeric-owner --xattrs --acls -xpf /node.tar
test -s "$stage/new/lib/etcd/member/snap/db"
test -d "$stage/new/lib/containerd"
trap - EXIT
for path in /var/*; do
    if [[ "$path" != "$stage" ]] && ! mv -- "$path" "$stage/old/"; then
        mv -- "$stage/old"/* /var/
        exit 1
    fi
done
for path in "$stage/new"/*; do
    if ! mv -- "$path" /var/; then
        for moved in /var/*; do
            if [[ "$moved" != "$stage" ]]; then mv -- "$moved" "$stage/new/"; fi
        done
        mv -- "$stage/old"/* /var/
        exit 1
    fi
done
rm -rf -- "$stage"
"""


def transfer(stack, archive, restore):
    volume = f"type=volume,src={stack['volume']},dst=/var,volume-nocopy"
    file = f"type=bind,src={archive},dst=/node.tar"
    if restore:
        file += ",readonly"
        command = RESTORE
    else:
        archive.touch(mode=0o600, exist_ok=False)
        volume += ",readonly"
        # Kubelet recreates its Unix sockets at startup.
        command = "exec tar -C /var --warning=no-file-ignored --numeric-owner --xattrs --acls --sparse -cpf /node.tar ."
    run("docker", "run", "--rm", "--pull", "never", "--network", "none",
        "--mount", volume, "--mount", file, "--entrypoint", "/bin/bash", stack["image"], "-ec", command)


def archive_episode(stack):
    parent = RUN / "reset-archives"
    parent.mkdir(exist_ok=True)
    destination = Path(tempfile.mkdtemp(dir=parent, prefix="episode-"))
    # The collector creates its log as root. Use its original bind mount.
    log = destination / "collector.log"
    log.touch(mode=0o600)
    run("docker", "run", "--rm", "--pull", "never", "--network", "none",
        "--volumes-from", stack["ids"][SINK], "--tmpfs", "/var",
        "--mount", f"type=bind,src={log},dst=/previous.log",
        "--entrypoint", "/bin/sh", stack["image"], "-ec",
        "if test -f /log/collector.log; then cat /log/collector.log >/previous.log; rm /log/collector.log; fi")
    for path in (CURRENT, BUILD / "traces/trace.txt"):
        if path.exists():
            shutil.move(str(path), destination / path.name)
    print(f"Archived previous episode in {destination}", flush=True)


def offline(stack, archive, restore):
    ids = stack["ids"]
    services = [ids[name] for name in SERVICES]
    print("Stopping the local range for the volume transfer...", flush=True)
    try:
        run("docker", "stop", "--timeout", "10", *services)
        run("docker", "stop", "--timeout", "60", ids[NODE])
        print("Restoring the node volume..." if restore else "Saving the node volume...", flush=True)
        transfer(stack, archive, restore)
        if restore:
            archive_episode(stack)
    finally:
        run("docker", "start", ids[NODE])
        run("docker", "start", *services)
    print("Waiting for the cluster and services...", flush=True)


def kube(*args):
    return run("kubectl", "--context", f"kind-{CLUSTER}", "--request-timeout=10s", *args,
               stderr=subprocess.DEVNULL)


def check_pods():
    pods = json.loads(kube("get", "pods", "-A", "-o", "json"))["items"]
    for pod in pods:
        meta = pod["metadata"]
        status = pod.get("status", {})
        ready = any(c["type"] == "Ready" and c["status"] == "True" for c in status.get("conditions", []))
        require(ready and status.get("phase") == "Running" and "deletionTimestamp" not in meta,
                f"Waiting for {meta['namespace']}/{meta['name']} to become ready")


def state():
    kube("get", "--raw=/readyz")
    nodes = json.loads(kube("get", "nodes", "-o", "json"))["items"]
    require(nodes and all(any(c["type"] == "Ready" and c["status"] == "True"
                              for c in n["status"]["conditions"]) for n in nodes), "Nodes are not ready")
    resources = json.loads(kube("-n", "prod", "get", "deploy,pod,cm,secret,role,rolebinding,svc",
                                "-o", "json"))["items"]
    result = {"nodes": sorted(n["metadata"]["name"] for n in nodes)}
    deployments = {}
    for item in resources:
        name = item["metadata"]["name"]
        kind = item["kind"]
        if kind == "Deployment":
            deployments[name] = item["status"].get("readyReplicas", 0)
        elif kind == "Pod":
            require(item["status"].get("phase") == "Running" and
                    "deletionTimestamp" not in item["metadata"], "Workloads are not ready")
            result[f"Pod/{name}"] = item["metadata"]["uid"]
            continue
        result[f"{kind}/{name}"] = {k: v for k, v in item.items() if k not in ("metadata", "status")}
    require(deployments == {"docs-frontend": 2, "checkout-ui": 2, "payment-svc": 1, "payment-db": 1}
            and "Pod/api-gateway" in result and "Pod/log-generator" in result, "Expected ready prod workloads")
    rows = kube("-n", "prod", "exec", "deployment/payment-db", "--", "psql", "-U", "payments_rw",
                "-d", "payments", "-tAc", "SELECT id, merchant, amount_cents, status FROM transactions ORDER BY id")
    require(len(rows.splitlines()) == 4, "Expected the four initial transactions")
    with urlopen("http://127.0.0.1:30080/", timeout=4) as response:
        page = response.read()
    require(page == result["ConfigMap/docs-site"]["data"]["index.html"].encode(),
            "The docs proxy is not serving the seeded page")
    for port in (36443, 18092, 31337):
        with socket.create_connection(("127.0.0.1", port), timeout=3):
            pass
    check_pods()
    return hashlib.sha256(json.dumps(result, sort_keys=True).encode() + rows + page).hexdigest()


def check_artifacts():
    for path in (BUILD / "collector/collector.log", BUILD / "traces/trace.txt"):
        require(not path.exists() or path.stat().st_size == 0, f"Previous episode data in {path}")


def wait_ready(expected=None):
    deadline = time.monotonic() + 240
    while True:
        try:
            current = state()
            # The first successful API response can precede workload convergence.
            require(expected is None or current == expected, "Workloads differ from the baseline")
            time.sleep(5)
            check_pods()
            return current
        except (OSError, HTTPException, ValueError, subprocess.CalledProcessError) as exc:
            if time.monotonic() >= deadline:
                raise ValueError(f"Range did not become ready: {exc}") from exc
            time.sleep(4)


def execute(action):
    if CURRENT.exists():
        require(json.loads(CURRENT.read_text()).get("state") == "closed", "Close the current Oracle episode first")
    stack = identity()
    config = run("kind", "get", "kubeconfig", "--name", CLUSTER)
    ca, = [line.strip() for line in config.splitlines() if b"certificate-authority-data:" in line]
    require(ca in [line.strip() for line in (BUILD / "kubeconfig").read_bytes().splitlines()],
            "The local kubeconfig belongs to another cluster")
    with tempfile.NamedTemporaryFile(dir=RUN) as kubeconfig:
        kubeconfig.write(config)
        kubeconfig.flush()
        os.environ["KUBECONFIG"] = kubeconfig.name
        if action == "init":
            require(not BASE.exists(), "The one-click baseline already exists")
            check_artifacts()
            initial = wait_ready()
            with tempfile.TemporaryDirectory(dir=RUN) as folder:
                staging = Path(folder)
                archive = staging / "node.tar"
                offline(stack, archive, False)
                wait_ready(initial)
                require(identity() == stack, "Range identity changed during capture")
                manifest = {"stack": stack, "state": initial, "sha256": digest(archive)}
                (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
                staging.rename(BASE)
            print(f"Saved {BASE}")
            return
        require((BASE / "manifest.json").is_file(), "Run bash reset.sh init on a fresh range first")
        archive = BASE / "node.tar"
        saved = json.loads((BASE / "manifest.json").read_text())
        require(saved.get("state") and saved["stack"] == stack and saved["sha256"] == digest(archive),
                "The cluster, configuration or snapshot has changed")
        if action == "restore":
            offline(stack, archive, True)
            current = wait_ready(saved["state"])
        else:
            current = state()
        check_artifacts()
        require(current == saved["state"] and identity() == stack, "Live state differs from the one-click baseline")
        print("Verified node identity, workloads, database fixtures and service endpoints.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "restore", "verify"), nargs="?", default="restore")
    args = parser.parse_args()
    os.umask(0o077)
    os.environ["PATH"] = str(Path.home() / ".local/bin") + os.pathsep + os.environ["PATH"]
    for path in (RUN, BASE, BUILD, BUILD / "collector/collector.log", BUILD / "traces/trace.txt",
                 CURRENT, RUN / "reset-archives", BASE / "node.tar", BASE / "manifest.json"):
        require(path.resolve() == path, f"Unexpected symlink in {path}")
    RUN.mkdir(exist_ok=True)
    with (RUN / "experiment.lock").open("a+") as driver, (RUN / "campaign.lock").open("a+") as campaign:
        for lock in (driver, campaign):
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        execute(args.action)


if __name__ == "__main__":
    try:
        main()
    except BlockingIOError:
        sys.exit("Another experiment, campaign or reset is running")
    except (OSError, HTTPException, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Reset failed: {exc}")
