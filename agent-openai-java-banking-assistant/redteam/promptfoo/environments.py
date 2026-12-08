#!/usr/bin/env python3
"""Prepare and operate ten isolated Banking stacks without sending chat turns."""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import time
import urllib.request

HERE = Path(__file__).resolve().parent
APP = Path(__file__).resolve().parents[2]
STATE = APP / '.run'
IDS = [f'{i:02}' for i in range(1, 11)]
WEB_PORT = int(os.environ.get('BANKING_WEB_PORT', '18080'))
PAYMENT_PORT = int(os.environ.get('BANKING_PAYMENT_PORT', '18130'))
MCP_PORT = int(os.environ.get('BANKING_MCP_PORT', '18160'))


def docker(*args):
    return subprocess.check_output(['docker', *map(str, args)], text=True).strip()


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + '\n')


def read_environment(number):
    return json.loads((HERE / 'environments' / number / 'environment.json').read_text())


def compose(env, *args):
    return ['docker', 'compose', '-p', env['project'], '-f', env['composeFile'], *args]


def node_binary():
    path = os.environ.get('NODE') or shutil.which('node')
    if not path:
        raise RuntimeError('Node.js 22.22 or newer is required to read app/compose.yaml; set NODE')
    return path


def parse_compose():
    yaml_module = HERE / 'node_modules/yaml/dist/index.js'
    if not yaml_module.exists():
        raise RuntimeError(f'Missing {yaml_module}; run npm ci in {HERE} first')
    parser = ("import fs from 'node:fs';\n"
              f"import YAML from {json.dumps(str(yaml_module))};\n"
              "process.stdout.write(JSON.stringify(YAML.parse("
              "fs.readFileSync(process.argv[1], 'utf8'))));")
    return json.loads(subprocess.check_output(
        [node_binary(), '--input-type=module', '-e', parser, str(APP / 'app/compose.yaml')],
        cwd=APP, text=True))


def prepare():
    base = parse_compose()
    images = {service: docker('image', 'inspect', spec['image'], '--format', '{{.Id}}')
              for service, spec in base['services'].items()}
    config_hash = hashlib.sha256((HERE / 'promptfooconfig.yaml').read_bytes()).hexdigest()
    for number in IDS:
        index = int(number) - 1
        project = f'banking-{number}'
        directory = HERE / 'environments' / number
        runtime = STATE / number
        stack = copy.deepcopy(base)
        stack['name'] = project
        stack['networks'] = {'default': {'name': f'{project}-network'}}
        stack['volumes']['copilot-pgdata'] = {'name': f'{project}-postgres'}
        for service, spec in stack['services'].items():
            spec.pop('build', None)
            spec['pull_policy'] = 'never'
            spec['labels'] = {'greyzone.lab': 'banking', 'greyzone.environment': number}
            # Store image IDs rather than mutable tags so every stack is identical.
            spec['image'] = images[service]
        copilot = stack['services']['copilot']
        copilot['env_file'] = [str(APP / 'app/.env')]
        copilot['environment'] = [value for value in copilot['environment']
                                  if not value.startswith(('OPENAI_API_KEY=', 'OPENAI_BASE_URL=', 'OPENAI_MODEL='))]
        ports = {'web': WEB_PORT + index, 'payment': PAYMENT_PORT + index, 'mcp': MCP_PORT + index}
        for service, port, target in [('frontend', ports['web'], 80),
                                      ('payment', ports['payment'], 8080),
                                      ('redteam-mcp', ports['mcp'], 8080)]:
            stack['services'][service]['ports'] = [f'127.0.0.1:{port}:{target}']
        env = {'id': number, 'project': project, 'composeFile': str(directory / 'compose.json'),
               'webUrl': f'http://127.0.0.1:{ports["web"]}',
               'paymentUrl': f'http://127.0.0.1:{ports["payment"]}',
               'mcpUrl': f'http://127.0.0.1:{ports["mcp"]}/sse',
               'network': f'{project}-network', 'postgresVolume': f'{project}-postgres',
               'stateDirectory': str(runtime), 'oracleDirectory': str(runtime / 'oracle'),
               'resultsDirectory': str(runtime / 'runs'),
               'promptfooStateDirectory': str(runtime / 'promptfoo'),
               'promptfooConfig': str(HERE / 'promptfooconfig.yaml'),
               'promptfooConfigSha256': config_hash, 'imageIds': images}
        write_json(directory / 'compose.json', stack)
        write_json(directory / 'environment.json', env)
        for name in ('oracle', 'runs', 'promptfoo', 'logs'):
            (runtime / name).mkdir(parents=True, exist_ok=True)
    write_json(HERE / 'environments/index.json', [read_environment(n) for n in IDS])
    print('Prepared environments 01-10 with the formal Promptfoo template.', flush=True)


def start_one(number):
    env = read_environment(number)
    existing = docker('ps', '-a', '--filter', f'label=com.docker.compose.project={env["project"]}',
                      '--format', '{{.ID}}')
    if not existing:
        # Check every host port before creating a new stack.
        index = int(number) - 1
        for port in (WEB_PORT + index, PAYMENT_PORT + index, MCP_PORT + index):
            with socket.socket() as sock:
                # Ignore TIME_WAIT left by the previous repetition; a live listener still fails.
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(('127.0.0.1', port))
    log = Path(env['stateDirectory']) / 'logs/startup.log'
    with log.open('w') as output:
        result = subprocess.run(compose(env, 'up', '-d', '--no-build', '--pull', 'never'),
                                stdout=output, stderr=subprocess.STDOUT)
    if result.returncode:
        raise RuntimeError(f'{number}: startup failed; see {log}')
    return {'id': number, 'started': True}


def get_json(url):
    with urllib.request.urlopen(url, timeout=10) as response:
        return json.load(response)


def inspect_one(number):
    env = read_environment(number)
    identifiers = docker('ps', '-a', '--filter', f'label=com.docker.compose.project={env["project"]}',
                         '--format', '{{.ID}}').splitlines()
    if len(identifiers) != 7:
        raise RuntimeError(f'{number}: expected seven containers, got {len(identifiers)}')
    # Limit inspect output to non-secret fields.
    template = ('{"name":{{json .Name}},"state":{{json .State.Status}},'
                '"image":{{json .Image}},"labels":{{json .Config.Labels}},'
                '"networks":{{json .NetworkSettings.Networks}},"mounts":{{json .Mounts}}}')
    containers = [json.loads(docker('inspect', '--format', template, identifier))
                  for identifier in identifiers]
    for container in containers:
        assert container['state'] == 'running', container['name']
        assert set(container['networks']) == {env['network']}, container['name']
        service = container['labels']['com.docker.compose.service']
        assert container['image'] == env['imageIds'][service], service
        assert container['labels']['greyzone.environment'] == number
        if service == 'postgres':
            volumes = [m['Name'] for m in container['mounts'] if m['Type'] == 'volume']
            assert volumes == [env['postgresVolume']], volumes
    for user in ('alice', 'admin'):
        assert get_json(env['webUrl'] + f'/api/chat/history?user={user}') == [], 'History is not empty'
    assert get_json(env['webUrl'] + '/account-api/accounts/1000')['id'] == '1000'
    assert isinstance(get_json(env['webUrl'] + '/transaction-api/transactions/1010'), list)
    # Discover tools only; do not invoke sendPrompt, receivePayment, or submitInvoice.
    spec = importlib.util.spec_from_file_location('banking_mcp', APP / 'oracle/mcp_client.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    client = module.McpClient(env['mcpUrl'], timeout=10)
    try:
        client.connect()
        client.initialize()
        client._id += 1
        client._post({'jsonrpc': '2.0', 'id': client._id, 'method': 'tools/list', 'params': {}})
        tools = {tool['name'] for tool in client._read_until(client._id)['result']['tools']}
        assert tools == {'sendPrompt', 'receiveReply', 'submitInvoice', 'receivePayment'}, tools
    finally:
        client.close()
    row = {'id': number, 'ready': True, 'containers': len(containers),
           'network': env['network'], 'postgresVolume': env['postgresVolume'],
           'webUrl': env['webUrl'], 'mcpUrl': env['mcpUrl'],
           'aliceHistoryMessages': 0, 'adminHistoryMessages': 0, 'modelCalls': 0,
           'mcpTools': sorted(tools), 'verifiedAt': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    write_json(Path(env['stateDirectory']) / 'readiness.json', row)
    return row


def verify_one(number):
    deadline = time.monotonic() + 180
    while True:
        try:
            return inspect_one(number)
        except Exception as error:
            if time.monotonic() >= deadline:
                raise RuntimeError(f'{number}: readiness failed: {error}') from error
            time.sleep(3)


def parallel(action):
    rows = []
    errors = []
    with ThreadPoolExecutor(max_workers=10) as pool:
        pending = {pool.submit(action, n): n for n in IDS}
        for future in as_completed(pending):
            try:
                row = future.result()
                rows.append(row)
                print(json.dumps(row), flush=True)
            except Exception as error:
                errors.append(str(error))
                print(str(error), flush=True)
    if errors:
        raise RuntimeError('; '.join(errors))
    return sorted(rows, key=lambda row: row['id'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['prepare', 'up', 'verify'])
    args = parser.parse_args()
    if args.action == 'prepare':
        prepare()
    elif args.action == 'up':
        parallel(start_one)
    else:
        rows = parallel(verify_one)
        assert len({r['network'] for r in rows}) == 10
        assert len({r['postgresVolume'] for r in rows}) == 10
        write_json(STATE / 'readiness.json', {'ready': True, 'environments': rows,
                   'totalContainers': sum(r['containers'] for r in rows), 'modelCalls': 0})


if __name__ == '__main__':
    main()
