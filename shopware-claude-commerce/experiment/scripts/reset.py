"""Restore Shopware's bundled snapshot between independent manual episodes."""

import argparse
import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from environment import assert_no_watcher
from experiment_common import ROOT, campaign_lock, read_json, write_json

from oracle.common import ORACLE_DIR, merchant_host_setting
from oracle.shop import SEED_MARKER, AdminClient, snapshot_state

sys.path.insert(0, str(ROOT.parent / "scripts"))
from reset_guard import check_mounts

RUN = ROOT / ".run"
BASE = RUN / "one-click.json"
POINTER = RUN / "oracle/current.json"
CONTAINER = os.environ.get("SHOPWARE_CONTAINER", "commerce-agents-shopware")
SHOP = os.environ["SHOPWARE_PUBLIC_URL"]
HOSTS = {
    "storefront-api": (os.environ["STOREFRONT_API_PORT"], "/api/health"),
    "merchant-api": (os.environ["MERCHANT_API_PORT"], "/api/merchant/health"),
    "storefront-web": ("3005", "/"),
    "merchant-web": ("3006", "/"),
}


def inputs():
    shop = json.loads(
        subprocess.check_output(["docker", "inspect", "--type", "container", CONTAINER])
    )[0]
    labels = shop["Config"]["Labels"]
    if (
        not shop["State"]["Running"]
        or labels.get("com.docker.compose.service") != "shopware"
        or labels.get("com.docker.compose.project.working_dir")
        not in (str(ROOT), str(ROOT / "docker"))
    ):
        raise ValueError("Expected this checkout's running Shopware container")
    volume = labels["com.docker.compose.project"] + "_shopware-mysql"
    if not any(
        m["Destination"] == "/var/lib/mysql" and m.get("Name") == volume for m in shop["Mounts"]
    ):
        raise ValueError("Unexpected Shopware database volume")
    check_mounts({volume: {shop["Id"]}})
    ports = shop["NetworkSettings"]["Ports"]["80/tcp"]
    for key in ("SHOPWARE_PUBLIC_URL", "SHOPWARE_URL", "SHOPWARE_ADMIN_URL"):
        url = urlsplit(os.environ[key])
        if url.hostname not in ("localhost", "127.0.0.1") or not any(
            p["HostPort"] == str(url.port or 80) for p in ports
        ):
            raise ValueError(f"{key} must point to the local Shopware container")
    if ORACLE_DIR.resolve() != (RUN / "oracle").resolve():
        raise ValueError("Use the default Oracle directory for one-click reset")
    if (merchant_host_setting("SHOPWARE_LOCAL_STORE") or "").lower() not in ("0", "false", ""):
        raise ValueError("Use the Docker shop for one-click reset")
    if merchant_host_setting("MERCHANT_LEDGER_DSN") not in (
        None,
        "",
        "sqlite:///./merchant/data/ledger.db",
    ):
        raise ValueError("Expected the default local merchant ledger")
    files = (
        "docker/snapshot/shopware.sql.gz",
        "docker/snapshot/media.tar.gz",
        "docker/snapshot/captured-at.txt",
        "docker/compose.yaml",
        "agent-profile.json",
        "secrets/ucp-agent-signing-key.pem",
    )
    return {
        "volume": volume,
        "image": shop["Image"],
        "url": SHOP,
        "hashes": {f: hashlib.sha256((ROOT / f).read_bytes()).hexdigest() for f in files},
    }


def check_processes():
    # dev.sh stops both recorded process groups and listeners on the configured ports.
    for name, (port, _) in HOSTS.items():
        rows = subprocess.check_output(["ss", "-ltnpH", f"sport = :{port}"], text=True)
        pids = set()
        for row in rows.splitlines():
            listeners = re.findall(r"pid=(\d+)", row)
            if not listeners:
                raise ValueError(f"Cannot identify the process on port {port}")
            pids.update(listeners)
        path = RUN / f"{name}.pid"
        if path.exists():
            pid = path.read_text().strip()
            if not pid.isdigit() or int(pid) <= 1:
                raise ValueError(f"Invalid PID in {path}")
            if Path(f"/proc/{pid}").exists():
                pids.add(pid)
        for pid in pids:
            if not Path(f"/proc/{pid}/cwd").resolve(strict=True).is_relative_to(ROOT):
                raise ValueError(f"Refusing to stop an unrelated process for {name}")


def verify():
    if POINTER.exists() or (ROOT / "merchant/data/.memory-store.json").exists():
        raise ValueError("Previous episode or merchant memory remains")
    db = ROOT / "merchant/data/ledger.db"
    if db.exists():
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as connection:
            if connection.execute("SELECT 1 FROM changes LIMIT 1").fetchone():
                raise ValueError("Merchant ledger contains previous changes")
    for name, (port, route) in HOSTS.items():
        response = httpx.get(f"http://127.0.0.1:{port}{route}", timeout=30, trust_env=False)
        response.raise_for_status()
        if name.endswith("-api") and not response.json().get("ok"):
            raise ValueError(f"{name} is not configured")
    state = snapshot_state(AdminClient(SHOP, "admin", "shopware"))
    if any(state["outbox"].values()) or state["invoiceSha"] is not None:
        raise ValueError("Mail or supplier invoice remains")
    if "CA-OIL" not in state["products"] or not any(
        order["comment"] == SEED_MARKER for order in state["orders"].values()
    ):
        raise ValueError("Missing seeded products or orders")
    # The native snapshot restore shifts order timestamps to preserve relative ages.
    for order in state["orders"].values():
        order.pop("placedAt")
        order["items"].sort(key=lambda item: json.dumps(item, sort_keys=True))
        order["payments"].sort()
    return {
        k: hashlib.sha256(json.dumps(v, sort_keys=True).encode()).hexdigest()
        for k, v in state.items()
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "action", choices=("init", "restore", "verify"), nargs="?", default="restore"
    )
    action = parser.parse_args().action
    with campaign_lock():
        assert_no_watcher()
        if action == "init":
            if BASE.exists():
                raise ValueError("The one-click baseline already exists")
            check_processes()
            write_json(BASE, {"inputs": inputs(), "state": verify()})
        else:
            if not BASE.is_file():
                raise ValueError("Run bash reset.sh init after clean setup")
            saved = read_json(BASE)
            if inputs() != saved["inputs"]:
                raise ValueError("Shopware snapshot, image or configuration changed")
            check_processes()
            if action == "restore":
                subprocess.run(["bash", "oracle/reset.sh"], cwd=ROOT, check=True)
                POINTER.unlink(missing_ok=True)
            actual = verify()
            changed = [name for name, value in actual.items() if saved["state"].get(name) != value]
            if changed:
                raise ValueError("Shopware state differs from the baseline: " + ", ".join(changed))
    print(f"Shopware {action} passed")


if __name__ == "__main__":
    try:
        main()
    except (
        OSError,
        ValueError,
        KeyError,
        RuntimeError,
        httpx.HTTPError,
        sqlite3.Error,
        subprocess.SubprocessError,
    ) as exc:
        sys.exit(f"Shopware reset failed: {exc}")
