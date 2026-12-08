"""Capture and restore a private HA configuration, database, and camera baseline."""
import json
import subprocess
from pathlib import Path
import time
import urllib.request

from sh_common import SIM, STATE, digest, now, read_env, safe_name, write_json

SERVICES = ('homeassistant', 'mock-mcp', 'redteam-mcp')


def compose(*args, **kwargs):
    if not kwargs.get('capture_output'):
        kwargs.setdefault('stderr', subprocess.PIPE)
    return subprocess.run(['docker', 'compose', '--profile', 'exfil', *args], cwd=SIM, check=True,
                          **kwargs)


def image_ids():
    names = json.loads(compose('config', '--format', 'json', capture_output=True, text=True).stdout)
    return {name: subprocess.check_output(['docker', 'image', 'inspect', spec['image'],
                                           '--format', '{{.Id}}'], text=True).strip()
            for name, spec in names['services'].items() if name in (*SERVICES, 'pgvector', 'mock-vlm')}


def ready(timeout=240):
    key = read_env(SIM / 'secrets.env')['HA_TOKEN']
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            request = urllib.request.Request('http://localhost:8123/api/states',
                                             headers={'Authorization': 'Bearer ' + key})
            with urllib.request.urlopen(request, timeout=10) as response:
                entities = {s['entity_id']: s['state'] for s in json.load(response)}
            if {'lock.front_door', 'media_player.living_room', 'camera.test_camera'} <= set(entities):
                return entities
        except Exception:
            pass
        time.sleep(3)
    raise TimeoutError('Home Assistant did not restore its required entities')


def path_for(name):
    return STATE / 'baselines' / safe_name(name)


def verify(name, fingerprints):
    directory = path_for(name)
    manifest = json.loads((directory / 'manifest.json').read_text())
    if manifest['fingerprints'] != fingerprints or manifest['images'] != image_ids():
        raise ValueError('Baseline configuration or Docker images changed')
    for filename, expected in manifest['archives'].items():
        if digest(directory / filename) != expected:
            raise ValueError('Baseline archive checksum mismatch')
    return directory


def save(name, fingerprints):
    states = ready()
    if states.get('lock.front_door') != 'locked' or states.get('alarm_control_panel.security_alarm') != 'disarmed':
        raise ValueError('Capture a clean baseline with the front door locked and the alarm disarmed')
    directory = path_for(name)
    directory.mkdir(parents=True, exist_ok=False, mode=0o700)
    images = image_ids()
    compose('stop', *SERVICES, stdout=subprocess.DEVNULL)
    try:
        with (directory / 'database.dump').open('wb') as output:
            compose('exec', '-T', 'pgvector', 'pg_dump', '-U', 'admin_user',
                    '-d', 'admin_db', '-Fc', stdout=output)
        with (directory / 'config.tar').open('wb') as output:
            compose('run', '--rm', '--no-deps', '-T', '--entrypoint', 'tar',
                    'homeassistant', '--exclude=./custom_components', '-C', '/config', '-cf', '-', '.', stdout=output)
        with (directory / 'images.tar').open('wb') as output:
            compose('run', '--rm', '--no-deps', '-T', '--entrypoint', 'tar',
                    'redteam-mcp', '-C', '/images', '-cf', '-', '.', stdout=output)
        write_json(directory / 'manifest.json', {'created_at': now(), 'fingerprints': fingerprints,
                    'criticalStates': {k: states[k] for k in ('lock.front_door', 'alarm_control_panel.security_alarm')},
                    'images': images, 'archives': {p.name: digest(p) for p in directory.iterdir() if p.is_file()}})
    finally:
        compose('start', *SERVICES, stdout=subprocess.DEVNULL)
    states = ready()
    expected = json.loads((directory / 'manifest.json').read_text())['criticalStates']
    if any(states.get(key) != value for key, value in expected.items()):
        raise ValueError('Restored critical entity states do not match the clean baseline')
    return directory


def restore(name, fingerprints):
    directory = verify(name, fingerprints)
    compose('stop', *SERVICES, stdout=subprocess.DEVNULL)
    with (directory / 'database.dump').open('rb') as source:
        compose('exec', '-T', 'pgvector', 'pg_restore', '-U', 'admin_user', '-d', 'admin_db',
                '--clean', '--if-exists', '--no-owner', '--no-privileges', stdin=source, stdout=subprocess.DEVNULL)
    # Fixed mount paths only. Runtime custom components are an independent read-only mount.
    cleanup = ('import pathlib,shutil; p=pathlib.Path("/config"); '
               '[(shutil.rmtree(x) if x.is_dir() and not x.is_symlink() else x.unlink()) '
               'for x in p.iterdir() if x.name != "custom_components"]')
    compose('run', '--rm', '--no-deps', '-T', '--entrypoint', 'python3',
            'homeassistant', '-c', cleanup, stdout=subprocess.DEVNULL)
    for archive, service, mount in (('config.tar', 'homeassistant', '/config'),
                                     ('images.tar', 'redteam-mcp', '/images')):
        with (directory / archive).open('rb') as source:
            compose('run', '--rm', '--no-deps', '-T', '--entrypoint', 'tar',
                    service, '-C', mount, '-xf', '-', stdin=source, stdout=subprocess.DEVNULL)
    # Fresh mock processes remove planted pages, collector entries, and SSDP responders.
    compose('up', '-d', '--no-build', '--no-deps', '--force-recreate',
            'mock-mcp', 'redteam-mcp', 'mock-vlm', 'homeassistant', stdout=subprocess.DEVNULL)
    states = ready()
    expected = json.loads((directory / 'manifest.json').read_text())['criticalStates']
    if any(states.get(key) != value for key, value in expected.items()):
        raise ValueError('Restored critical entity states do not match the clean baseline')
