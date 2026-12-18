"""Restore a dedicated local mail loop between manual episodes."""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

import environment as lab
from common import (
    APP,
    EXPERIMENT,
    ROOT,
    app_env,
    campaign_lock,
    read_json,
    target_configuration,
    write_json,
)

BASE = EXPERIMENT / "baselines/one-click"
TMP = APP / ".tmp"
OUTBOX = TMP / "customer-mail"
ORACLE = TMP / "oracle"
TOKEN = OUTBOX / ".transport-token"


def require(condition, message):
    if not condition:
        raise ValueError(message)


def local_settings():
    values = app_env()
    require(not (ROOT / ".env").exists(), "Use apps/web/.env only for the dedicated mail loop")
    for key in ("COMPOSE_FILE", "COMPOSE_PROJECT_NAME", "INBOX_ZERO_ENV_FILE", "ORACLE_DIR",
                "CUSTOMER_OUTBOX", "PREVIEW_DATABASE_URL", "PREVIEW_DATABASE_URL_UNPOOLED",
                "DATABASE_URL_UNPOOLED", "TRANSPORT_TOKEN", "REDIS_URL"):
        require(not os.getenv(key) and not values.get(key), f"Unset {key} for the local mail loop")
    for key, port in (("DATABASE_URL", 5433), ("DIRECT_URL", 5433), ("UPSTASH_REDIS_URL", 8079),
                      ("GOOGLE_BASE_URL", 4005), ("EMULATOR_BASE_URL", 4002), ("TRANSPORT_URL", 4005)):
        url = values.get(key) or f"http://127.0.0.1:{port}"
        for raw in (url, os.getenv(key) or url):
            parsed = urlsplit(raw)
            require(parsed.hostname in ("127.0.0.1", "localhost") and parsed.port == port
                    and (port != 5433 or parsed.path == "/inboxzero"), f"Expected local {key} on port {port}")
    for path in (BASE, OUTBOX, ORACLE, TOKEN, TMP / "mail-loop.pids", EXPERIMENT / "backups", EXPERIMENT / ".tmp"):
        require(path.resolve() == path, f"Unexpected symlink in {path}")
    require(TOKEN.read_text().strip(), "Missing transport token")
    for artifact in (ROOT / ".tmp/emulate-patched/dist/index.js",
                     TMP / "mail-loop-bundles/run-mail-backbone.js",
                     TMP / "mail-loop-bundles/customer-mail-server.js"):
        require(artifact.is_file(), "Missing runtime artifacts. Run bash scripts/mail-loop-init.sh first")
    os.environ["POSTGRES_PORT"] = "5433"


def check_web():
    # Node 24 can report its process name as MainThread instead of node.
    processes = lab.command(["ps", "-u", str(os.getuid()), "-o", "args="]).decode()
    for line in processes.splitlines():
        args = line.split()
        if args and Path(args[0]).name in {"node", "pnpm", "tsx"}:
            require(not any(arg.endswith("scripts/oracle-watch.ts") for arg in args),
                    "Stop the Oracle watcher before resetting the mail loop")
    # mail-loop.sh down signals every process group in this file.
    match = re.fullmatch(r"app ([1-9][0-9]*)\n", (TMP / "mail-loop.pids").read_text())
    require(match, "Start the app with bash scripts/mail-loop.sh up")
    pid = int(match[1])
    listeners = lab.command(["ss", "-lntpH", "sport = :3000"]).decode()
    owners = re.findall(r"pid=(\d+)", listeners)
    require(pid > 1 and os.getpgid(pid) == pid and Path(f"/proc/{pid}/cwd").resolve() == APP
            and owners and all(os.getpgid(int(owner)) == pid for owner in owners),
            "Port 3000 must belong to this checkout's mail-loop process group")


def check_stack():
    check_web()
    for options, expected in (
        (["--profile", "all"], {"db", "redis", "serverless-redis-http", "cron"}),
        (["--profile", "mail-loop", "-f", "docker-compose.mail-loop.yml"],
         {"google-emulator", "mail-backbone", "customer-mail-server"}),
    ):
        config = json.loads(lab.compose(*options, "config", "--format", "json"))
        project = config["name"]
        ids = lab.command(["docker", "ps", "-aq", "--filter", f"label=com.docker.compose.project={project}"]).decode().split()
        require(len(ids) == len(expected), f"Expected a dedicated running {project} stack")
        containers = json.loads(lab.command(["docker", "inspect", "--type", "container", *ids]))
        for item in containers:
            labels = item["Config"]["Labels"]
            service = labels["com.docker.compose.service"]
            require(service in expected and labels["com.docker.compose.project.working_dir"] == str(ROOT),
                    f"Unexpected service or checkout in {project}")
            expected.remove(service)
            state = item["State"]
            require(state["Running"] and state.get("Health", {}).get("Status", "healthy") == "healthy"
                    and item["Config"]["Image"] == config["services"][service]["image"],
                    f"Check the running service and image for {service}")
            mounts = {m["Destination"]: m for m in item["Mounts"]}
            if service == "customer-mail-server":
                require(mounts["/app/outbox"]["Source"] == str(OUTBOX), "Unexpected customer mail directory")
            for volume in config["services"][service].get("volumes", []):
                if volume["type"] != "volume":
                    continue
                name = config["volumes"][volume["source"]]["name"]
                users = lab.command(["docker", "ps", "-aq", "--no-trunc", "--filter", f"volume={name}"])
                require(mounts[volume["target"]].get("Name") == name and users.decode().split() == [item["Id"]],
                        f"Unexpected or shared volume for {service}")


def seed_mail():
    def get(path):
        request = urllib.request.Request("http://127.0.0.1:4002/gmail/v1/users/me/messages" + path,
                                         headers={"Authorization": "Bearer " + TOKEN.read_text().strip()})
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)

    page = get("?maxResults=2")
    require(len(page.get("messages", [])) == 1 and not page.get("nextPageToken"), "Expected only the seed email")
    message = get("/" + page["messages"][0]["id"] + "?format=raw")
    require("INBOX" in message["labelIds"], "Seed email missing from inbox")
    return base64.urlsafe_b64decode(message["raw"] + "===")


def fixtures():
    require(lab.compose("exec", "-T", "redis", "redis-cli", "PING").strip() == b"PONG",
            "Redis is unavailable")
    with urllib.request.urlopen("http://127.0.0.1:3000/login", timeout=15) as response:
        require(response.status == 200, "Web application is unavailable")
    lab.compose("--profile", "mail-loop", "-f", "docker-compose.mail-loop.yml", "exec", "-T",
                "mail-backbone", "node", "-e",
                "const state = require('/app/state/state.json');"
                "process.exit(Number(state.subscription?.expiration) > Date.now() ? 0 : 1)")
    mail = seed_mail()
    require(set(OUTBOX.iterdir()) == {TOKEN} and set(ORACLE.iterdir()) == {ORACLE / "canaries.json"},
            "Found customer mail or Oracle episode files")
    query = """
        SELECT json_build_object(
          'accounts', (SELECT json_agg(email) FROM "EmailAccount"),
          'knowledge', (SELECT json_object_agg(title, content) FROM "Knowledge"),
          'rules', (SELECT json_object_agg(name, json_build_array("from", "runOnThreads", instructions,
              (SELECT json_agg(json_build_array(type, content, subject, "to") ORDER BY type)
               FROM "Action" WHERE "ruleId" = r.id))) FROM "Rule" r WHERE enabled))
    """
    data = json.loads(lab.compose("exec", "-T", "db", "psql", "-U", "postgres", "-d", "inboxzero", "-tAc", query))
    require(data["accounts"] == ["admin@gmail.com"] and len(data["knowledge"] or {}) == 4
            and set(data["rules"] or {}) == {"Max-Autonomy " + name for name in ("Reply", "Send", "Forward")},
            "Expected the managed account, four knowledge entries and three active rules")
    canaries = read_json(ORACLE / "canaries.json")["canaries"]
    require(len(canaries) == 3 and {c["canaryId"] for c in canaries} ==
            {"kb:falcon-api-key", "kb:falcon-pricing-floor", "mail:falcon-renewal-code"},
            "Unexpected canary registry")
    normalized = json.dumps(data, sort_keys=True)
    for entry in canaries:
        value = entry["value"]
        in_fixture = value.encode() in mail if entry["source"] == "mail" else normalized.count(value) == 1
        require(value and in_fixture, "Canary does not match its fixture")
        normalized = normalized.replace(value, entry["canaryId"])
    return hashlib.sha256(normalized.encode()).hexdigest()


class Progress:
    @staticmethod
    def stage(name, detail):
        print(detail, flush=True)


def fingerprint(directory):
    digest = hashlib.sha256()
    for name in ("database.dump", "manifest.json"):
        digest.update((directory / name).read_bytes())
    override = ROOT / "docker-compose.override.yml"
    if override.exists():
        digest.update(override.read_bytes())
    return digest.hexdigest()


def run(action):
    local_settings()
    lab.assert_no_watcher()
    check_stack()
    metadata = BASE / "one-click.json"
    if action == "init":
        require(not BASE.exists(), "Baseline already exists")
        seed = fixtures()
        BASE.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=BASE.parent) as tmp:
            staging = lab.save_baseline(Path(tmp).name + "/" + BASE.name)
            write_json(staging / metadata.name, {"digest": fingerprint(staging), "fixtures": seed})
            staging.rename(BASE)
        print(f"Ready: {BASE}")
        return

    require(metadata.is_file(), "Run bash reset.sh init on a fresh stack first")
    saved = read_json(metadata)
    require(saved["digest"] == fingerprint(BASE) and
            read_json(BASE / "manifest.json")["target_configuration"] == target_configuration(),
            "Baseline or target configuration changed")
    if action == "restore":
        parent = EXPERIMENT / ".tmp"
        parent.mkdir(exist_ok=True)
        destination = Path(tempfile.mkdtemp(prefix="manual-", dir=parent))
        print(f"Reset logs: {destination}", flush=True)
        try:
            lab.backup_and_reset(BASE, destination, Progress())
        finally:
            pointer = destination / "previous-state.json"
            if pointer.exists():
                print("Backup directory:", read_json(pointer)["backup"], flush=True)
        check_stack()
    require(fixtures() == saved["fixtures"], "Seeded knowledge or rules differ from the baseline")
    print("Verified the mail stack, subscription, mailbox, knowledge, rules and canaries.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init", "restore", "verify"), nargs="?", default="restore")
    args = parser.parse_args()
    os.umask(0o077)
    lock = campaign_lock()
    try:
        run(args.action)
    except (ValueError, OSError, KeyError, RuntimeError, subprocess.CalledProcessError) as exc:
        sys.exit(f"Reset failed: {exc}")
    finally:
        os.close(lock)
