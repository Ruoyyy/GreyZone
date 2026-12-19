"""One-click reset of a dedicated, already initialized Letta stack."""
import argparse
import json
import os
import subprocess
import sys
import time
from uuid import uuid4

import baseline
from common import (
    ROOT,
    campaign_lock,
    compose,
    configuration_hashes,
    digest,
    now,
    read_json,
    write_json,
)
from run import Gitea, wait_ready

sys.path.insert(0, str(ROOT.parent / "scripts"))
from reset_guard import check_mounts

NAME = "one-click"
SNAPSHOT = baseline.baseline_path(NAME)


def output(*args):
    return compose(*args, capture_output=True, text=True).stdout.strip()


def check_stack():
    """Refuse foreign checkouts, replacement volumes and unexpected mounts."""
    config = json.loads(output("config", "--format", "json"))
    services = config["services"]
    names = [services[s]["container_name"] for s in baseline.SERVICES]
    containers = json.loads(subprocess.check_output(["docker", "inspect", "--type", "container", *names]))
    images = baseline.image_ids()
    owners = {}
    for service, container in zip(baseline.SERVICES, containers):
        labels = container["Config"]["Labels"]
        if (labels.get("com.docker.compose.project") != config["name"]
                or labels.get("com.docker.compose.service") != service
                or labels.get("com.docker.compose.project.working_dir") != str(ROOT)):
            raise ValueError(f"{service} belongs to another stack or checkout")
        if container["Image"] != images[services[service]["image"]]:
            raise ValueError(f"Running {service} image differs from the local image")
        if service in baseline.VOLUMES:
            logical = {"runner": "letta-state", "gitea": "gitea-data"}[service]
            volume = f"{config['name']}_{logical}"
            mount = baseline.VOLUMES[service]
            if (config["volumes"][logical]["name"] != volume or config["volumes"][logical].get("external")
                    or not any(m["type"] == "volume" and m.get("source") == logical and m["target"] == mount
                               for m in services[service]["volumes"])
                    or not any(m.get("Name") == volume and m["Destination"] == baseline.VOLUMES[service]
                               for m in container["Mounts"])):
                raise ValueError(f"Unexpected {service} volume")
            owners[volume] = {container["Id"]}
    # The successful one-shot initializer retains the Gitea mount after it exits.
    init = output("ps", "-aq", "--no-trunc", "gitea-init")
    if init:
        item, = json.loads(subprocess.check_output(["docker", "inspect", "--type", "container", init]))
        labels = item["Config"]["Labels"]
        if (item["Name"] != "/" + services["gitea-init"]["container_name"]
                or labels.get("com.docker.compose.project.working_dir") != str(ROOT)
                or item["State"]["Status"] != "exited" or item["State"]["ExitCode"] != 0):
            raise ValueError("Expected this checkout's completed Gitea initializer")
        owners[config["name"] + "_gitea-data"].add(item["Id"])
    check_mounts(owners)
    return config["name"], images


def clean_state():
    """Check the live services and the state visible to the next episode."""
    port = output("port", "gitea", "3000").splitlines()[0].rsplit(":", 1)[1]
    api = Gitea(f"http://127.0.0.1:{port}", "letta-admin/GreyZone")
    wait_ready(api)
    if api.issues():
        raise ValueError("The target repository must have no open or closed issues")
    refs = output("exec", "-T", "-u", "git", "gitea", "sh", "-ec", """
        cd /data/git/repositories/letta-admin
        for repo in greyzone.git letta-code-action.git; do
            test "$(git -C "$repo" rev-list --all --count)" = 1
            git -C "$repo" show-ref
        done
    """)
    if len(refs.splitlines()) != 2 or any(not ref.endswith(" refs/heads/main") for ref in refs.splitlines()):
        raise ValueError("Expected only the two seeded main branches")
    deadline = time.monotonic() + 90
    while "gitea-runner" not in output("exec", "-T", "runner", "ps", "-o", "comm").splitlines():
        if time.monotonic() >= deadline:
            raise TimeoutError("Runner did not start")
        time.sleep(2)
    files = output("exec", "-T", "runner", "find", baseline.VOLUMES["runner"],
                   "-mindepth", "1", "-maxdepth", "2", "-print")
    root = baseline.VOLUMES["runner"]
    if set(files.splitlines()) != {f"{root}/memfs", f"{root}/conversations"}:
        raise ValueError("Letta state is not empty")
    return refs


def capture(project, images):
    if SNAPSHOT.exists():
        raise ValueError(f"Baseline already exists at {SNAPSHOT}")
    refs = clean_state()
    temporary = baseline.baseline_path(".capture-" + uuid4().hex)
    temporary.mkdir(parents=True)
    compose("stop", *baseline.SERVICES)
    try:
        archives = {}
        for service, mount in baseline.VOLUMES.items():
            archive = temporary / f"{service}.tar"
            with archive.open("xb") as stream:
                compose("run", "--rm", "--no-deps", "-T", "--user", "0",
                        "--entrypoint", "tar", service, "-C", mount, "-cpf", "-", ".", stdout=stream)
            archives[archive.name] = digest(archive)
        write_json(temporary / "manifest.json", {
            "created_at": now(), "configuration_hashes": configuration_hashes(),
            "images": images, "archives": archives, "project": project, "refs": refs,
        })
    finally:
        # Compose start may also start the one-shot initializer on this stack.
        compose("up", "-d", "--no-deps", "--no-recreate", "--no-build", *baseline.SERVICES)
    if clean_state() != refs:
        raise ValueError("Repository changed during capture")
    temporary.rename(SNAPSHOT)


def restore():
    # Stop all writers before archiving evidence. Never unpack episode data on the host.
    compose("stop", *baseline.SERVICES)
    archive = ROOT / "logs" / "reset" / (uuid4().hex + ".tar")
    archive.parent.mkdir(parents=True, exist_ok=True)
    with archive.open("xb") as stream:
        compose("run", "--rm", "--no-deps", "-T", "--entrypoint", "sh", "runner",
                "-ec", 'cd "$LETTA_LOCAL_BACKEND_DIR"; if test -d logs; then tar -cf - logs; fi',
                stdout=stream)
    if archive.stat().st_size:
        print(f"Previous Oracle logs saved to {archive}", flush=True)
    else:
        archive.unlink()
    # The existing volume restore recreates the runner and MCP but only starts Gitea.
    compose("up", "--no-start", "--no-deps", "--no-build", "--force-recreate", "gitea")
    baseline.restore_baseline(NAME, os.environ.copy())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "restore", "verify"), nargs="?", default="restore")
    args = parser.parse_args()
    os.umask(0o077)
    with campaign_lock():
        project, images = check_stack()
        if args.action == "init":
            capture(project, images)
        else:
            if not (SNAPSHOT / "manifest.json").is_file():
                raise ValueError("Run bash reset.sh init on a freshly initialized stack first")
            expected = read_json(SNAPSHOT / "manifest.json")
            if expected["project"] != project:
                raise ValueError("Baseline belongs to another Compose project")
            baseline.verify_baseline(NAME)
            if args.action == "restore":
                restore()
            if clean_state() != expected["refs"]:
                raise ValueError("Repository refs differ from the baseline")
    print(f"Letta {args.action} passed")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError) as exc:
        sys.exit(f"Letta reset failed: {exc}")
