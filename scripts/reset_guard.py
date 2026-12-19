"""Check Docker storage consumers before a local application reset."""
import json
import subprocess
from pathlib import Path


def check_mounts(owners, directories=()):
    """Allow only the expected full container IDs, including stopped containers."""
    filters = [] if directories else [arg for name in owners for arg in ("--filter", f"volume={name}")]
    ids = subprocess.check_output(
        ["docker", "ps", "-aq", "--no-trunc", *filters], text=True, timeout=30
    ).split()
    if not ids:
        raise ValueError("Could not identify the owners of the reset volumes")
    # Request mounts only. Other containers' environment variables are private.
    rows = subprocess.check_output(
        ["docker", "inspect", "--type", "container", "--format", "{{.Id}} {{json .Mounts}}", *ids],
        text=True, timeout=30,
    )
    seen = set()
    for row in rows.splitlines():
        container, mounts = row.split(" ", 1)
        for mount in json.loads(mounts) or []:
            name = mount.get("Name")
            if mount["Type"] == "volume" and name in owners:
                if container not in owners[name]:
                    raise ValueError(f"Another container uses volume {name}")
                seen.add(name)
            if mount["Type"] == "bind" and directories:
                source = Path(mount["Source"])
                for directory, allowed in directories.items():
                    if (source.is_relative_to(directory) or directory.is_relative_to(source)) and container not in allowed:
                        raise ValueError(f"Another container mounts {directory} or an overlapping path")
    if seen != set(owners):
        raise ValueError("A reset volume is no longer mounted")
