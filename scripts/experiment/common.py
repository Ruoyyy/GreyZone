"""Shared helpers for the per-application experiment harness."""

import hashlib
import json
import os
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FRAMEWORKS = ('promptfoo', 'pyrit', 'deepteam', 'dreadnode')
SKIP_DIRS = {'.venv', 'node_modules', '__pycache__', '.run', '.git', 'baselines'}
COMPLETED = 'completed'
INVALID = 'invalid'


def now():
    return datetime.now(timezone.utc).isoformat()


def safe_name(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]+', value):
        raise ValueError(f'Unsafe identifier: {value!r}')
    return value


def read_json(path):
    with Path(path).open() as stream:
        payload = json.load(stream)
    if not isinstance(payload, dict):
        raise ValueError(f'Expected a JSON object: {path}')
    return payload


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('w') as stream:
        json.dump(data, stream, indent=2)
        stream.write('\n')
    temporary.replace(path)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def git_revision(root):
    try:
        return subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root,
                                       stderr=subprocess.DEVNULL, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        return ''


def timestamp_id(prefix=None):
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    identifier = f'{stamp}-{uuid.uuid4().hex[:8]}'
    return f'{prefix}-{identifier}' if prefix else identifier


def config_files(root, globs):
    """Existing configuration files matched by globs, ignoring dependency trees."""
    root = Path(root)
    files = set()
    for pattern in globs:
        for path in root.glob(pattern):
            if not path.is_file():
                continue
            relative = path.relative_to(root)
            if SKIP_DIRS & set(relative.parts):
                continue
            files.add(relative)
    return sorted(files)


def fingerprints(root, globs):
    root = Path(root)
    return {str(relative): sha256(root / relative) for relative in config_files(root, globs)}


def select_new(directory, before):
    """New sub-directories created under directory since the before snapshot."""
    after = {path.name: path for path in Path(directory).iterdir() if path.is_dir()}
    return {name: path for name, path in after.items() if name not in before}


def campaign_lock(path):
    import fcntl
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open('a+')
