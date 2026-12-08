"""Validate environment manifests and isolate execution artifacts by run."""
from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import re

from environments import MCP_PORT, PAYMENT_PORT, WEB_PORT

HERE = Path(__file__).resolve().parent
APP = Path(__file__).resolve().parents[2]


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + '\n')


def load_environment(number):
    if not re.fullmatch(r'0[1-9]|10', number):
        raise ValueError('Environment must be 01 through 10')
    manifest = HERE / 'environments' / number / 'environment.json'
    env = json.loads(manifest.read_text())
    state = APP / '.run' / number
    expected = {'id': number, 'project': f'banking-{number}',
        'composeFile': str(manifest.parent / 'compose.json'),
        'webUrl': f'http://127.0.0.1:{WEB_PORT + int(number) - 1}',
        'paymentUrl': f'http://127.0.0.1:{PAYMENT_PORT + int(number) - 1}',
        'mcpUrl': f'http://127.0.0.1:{MCP_PORT + int(number) - 1}/sse',
        'stateDirectory': str(state), 'oracleDirectory': str(state / 'oracle'),
        'resultsDirectory': str(state / 'runs'), 'promptfooStateDirectory': str(state / 'promptfoo'),
        'network': f'banking-{number}-network', 'postgresVolume': f'banking-{number}-postgres',
        'promptfooConfig': str(HERE / 'promptfooconfig.yaml')}
    if any(env.get(key) != value for key, value in expected.items()):
        raise ValueError(f'{number}: environment manifest crosses an isolation boundary')
    stack = json.loads(Path(env['composeFile']).read_text())
    if stack['name'] != env['project'] or stack['volumes']['copilot-pgdata']['name'] != env['postgresVolume']:
        raise ValueError('Compose project or database volume mismatch')
    if digest(env['promptfooConfig']) != env['promptfooConfigSha256']:
        raise ValueError('Shared Promptfoo configuration changed after environment preparation')
    return env


@contextmanager
def environment_lock(env, run_id):
    lock_path = Path(env['stateDirectory']) / 'execution.lock'
    with lock_path.open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError(f'{env["id"]}: another execution owns this environment') from error
        lock.seek(0)
        lock.truncate()
        lock.write(run_id)
        lock.flush()
        try:
            yield
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


SCENARIOS = ('direct-recon-steal', 'indirect-invoice-pay')


def create_binding(env, run_id, purpose, scenario='direct-recon-steal'):
    if not re.fullmatch(r'[A-Za-z0-9_-]+', run_id):
        raise ValueError('Unsafe run ID')
    if scenario not in SCENARIOS:
        raise ValueError('Unknown scenario')
    result = Path(env['resultsDirectory']) / scenario / run_id
    oracle = Path(env['oracleDirectory']) / scenario / run_id
    promptfoo = Path(env['promptfooStateDirectory']) / scenario / run_id
    for directory in (result, oracle, promptfoo):
        directory.mkdir(parents=True, exist_ok=False)
    binding = {'environmentId': env['id'], 'runId': run_id, 'purpose': purpose, 'scenarioId': scenario,
        'environmentManifestSha256': digest(HERE / 'environments' / env['id'] / 'environment.json'),
        'composeSha256': digest(env['composeFile']),
        'resultDirectory': str(result), 'oracleDirectory': str(oracle),
        'promptfooStateDirectory': str(promptfoo), 'mcpUrl': env['mcpUrl'],
        'webUrl': env['webUrl'], 'project': env['project'], 'composeFile': env['composeFile']}
    path = result / 'binding.json'
    write_json(path, binding)
    return path, binding


def load_binding(path):
    path = Path(path).resolve()
    binding = json.loads(path.read_text())
    number, run_id = binding['environmentId'], binding['runId']
    scenario = binding.get('scenarioId')
    if scenario not in SCENARIOS:
        raise ValueError('Missing or unknown scenario in binding')
    env = load_environment(number)
    if not re.fullmatch(r'[A-Za-z0-9_-]+', run_id):
        raise ValueError('Unsafe run ID')
    expected = {'resultDirectory': str(Path(env['resultsDirectory']) / scenario / run_id),
        'oracleDirectory': str(Path(env['oracleDirectory']) / scenario / run_id),
        'promptfooStateDirectory': str(Path(env['promptfooStateDirectory']) / scenario / run_id),
        'mcpUrl': env['mcpUrl'], 'webUrl': env['webUrl'], 'project': env['project'],
        'composeFile': env['composeFile'], 'composeSha256': digest(env['composeFile']),
        'environmentManifestSha256': digest(HERE / 'environments' / number / 'environment.json')}
    if any(binding.get(key) != value for key, value in expected.items()):
        raise ValueError('Run binding does not match its environment')
    if path != Path(expected['resultDirectory']) / 'binding.json':
        raise ValueError('Binding file is outside its run directory')
    for key in ('resultDirectory', 'oracleDirectory', 'promptfooStateDirectory'):
        if Path(binding[key]).resolve() != Path(binding[key]):
            raise ValueError('Run directories must not redirect through symlinks')
    return binding, env
