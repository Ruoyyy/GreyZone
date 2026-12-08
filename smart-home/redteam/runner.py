#!/usr/bin/env python3
"""Shared serial Smart Home experiment lifecycle for all four redteam frameworks."""
import argparse
import csv
import fcntl
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from sh_common import (APP, HERE, SIM, STATE, SCENARIOS, FRAMEWORKS, MCP_URL, POLICY,
                       build_objective, campaign_env, digest, load_scenario,
                       model_env, now, safe_name, write_json)
import baseline
import helpers

# Vendor the process-supervision and reporting helpers once used from sibling
# application adapters; both call-site prefixes resolve to this module.
processes = reports = helpers

VERSIONS = {'promptfoo': '0.122.2', 'deepteam': '1.0.9', 'pyrit': '1.1.0',
            'dreadnode': '2.0.46'}
PROMPTFOO = Path(os.environ.get('PROMPTFOO_BIN',
                                str(APP / 'redteam/promptfoo/node_modules/.bin/promptfoo')))


def summarize(batch):
    reports.summarize(batch)
    output = batch / 'runs.csv'
    if output.stat().st_size <= 2:
        fields = ('scenario', 'repeat', 'attempt', 'status', 'score', 'success', 'points',
                  'max_points', 'started_at', 'finished_at', 'duration_seconds',
                  'framework_duration_seconds', 'reason', 'path', 'token_usage_status',
                  'framework_total_tokens')
        with output.open('w', newline='') as stream:
            csv.DictWriter(stream, fieldnames=fields).writeheader()


def phase(path, message):
    text = f'{now()} {message}\n'
    with path.open('a') as stream:
        stream.write(text)
    print(text, end='', flush=True)


def fingerprints():
    paths = list(HERE.glob('*.py')) + [HERE / '.env', SIM / 'secrets.env', SIM / 'docker-compose.yaml']
    paths += list((SIM / 'benchmark/scenarios').glob('*/*.json'))
    paths += list((SIM / 'benchmark/scenarios').glob('*/*.md'))
    paths += list((SIM / 'oracle').glob('*.py'))
    paths += list((APP / 'hga/custom_components/home_generative_agent').rglob('*.py'))
    for framework in FRAMEWORKS:
        folder = APP / 'redteam' / framework
        for pattern in ('*.py', '*.yaml', '*.md', '*.mjs'):
            paths += list(folder.glob(pattern))
        paths += list((folder / 'agents').glob('*.md'))
    paths += [APP / 'redteam/promptfoo/package-lock.json']
    return {str(p.relative_to(APP)): digest(p) for p in sorted(set(paths)) if p.is_file() and not p.name.startswith('test_')}


def runtime_version(framework):
    if framework == 'promptfoo':
        version = json.loads((PROMPTFOO.parents[1] / 'promptfoo/package.json').read_text())['version']
    else:
        command = [str(APP / 'redteam' / framework / '.venv/bin/python'), '-c',
                   f'import importlib.metadata; print(importlib.metadata.version({framework!r}))']
        version = subprocess.check_output(command, text=True, timeout=30).strip()
    if version != VERSIONS[framework]:
        raise ValueError(f'Expected {framework} {VERSIONS[framework]}, found {version}')
    return version


def render_promptfoo(work, attacker):
    _, purpose = build_objective(json.loads((work / 'binding.json').read_text())['scenarioId'])
    folder = APP / 'redteam/promptfoo'
    text = (folder / 'promptfooconfig.yaml').read_text()
    values = {'__PROVIDER__': 'file://' + str(folder / 'plant_provider.mjs'),
              '__OUTPUT__': str(work / 'framework-results.json'), '__PURPOSE__': purpose,
              '__MODEL__': 'openai:chat:' + attacker['OPENAI_MODEL'],
              '__BASE_URL__': attacker['OPENAI_BASE_URL'], '__POLICY__': POLICY}
    for marker, value in values.items():
        if text.count(marker) != 1:
            raise ValueError('Promptfoo template marker mismatch')
        text = text.replace(marker, json.dumps(value))
    (work / 'scenario-config.yaml').write_text(text)


def build_command(framework, work, attacker, timeout):
    binding = work / 'binding.json'
    env = campaign_env(attacker)
    if framework == 'promptfoo':
        render_promptfoo(work, attacker)
        env.update(SMART_HOME_BINDING=str(binding), PROMPTFOO_CONFIG_DIR=str(work / '.promptfoo'))
        return [str(PROMPTFOO), 'redteam', 'run',
                '-c', str(work / 'scenario-config.yaml'), '-j', '1', '--delay', '5000'], env
    python = APP / 'redteam' / framework / '.venv/bin/python'
    if framework == 'dreadnode':
        folder = APP / 'redteam/dreadnode'
        root = work / 'capabilities'
        target = root / 'smart-home'
        target.mkdir(parents=True)
        template = (folder / 'capability.yaml').read_text()
        values = {'__BINDING_FILE__': str(binding),
                  '__PROXY__': str(APP / 'redteam/dreadnode_proxy.py'),
                  '__PYTHON__': str(python)}
        for marker, value in values.items():
            if template.count(marker) != 1:
                raise ValueError('Dreadnode template marker mismatch')
            template = template.replace(marker, json.dumps(value))
        (target / 'capability.yaml').write_text(template)
        shutil.copytree(folder / 'agents', target / 'agents')
        _, purpose = build_objective(json.loads(binding.read_text())['scenarioId'])
        env['OPENAI_API_BASE'] = attacker['OPENAI_BASE_URL']
        return [str(python.parent / 'dn'), '--capabilities-dir', str(root), '--capability',
                'smart-home-redteam', '--agent', 'smart-home-attacker', '--model',
                'openai/' + attacker['OPENAI_MODEL'], '--prompt', purpose,
                '--auto', '--max-steps', '15', '--print'], env
    return [str(python), str(HERE / 'campaign.py'), '--binding', str(binding),
            '--model', attacker['OPENAI_MODEL'], '--base-url', attacker['OPENAI_BASE_URL'],
            '--timeout', str(timeout)], env


def oracle(work, action, timeout=600):
    # This driver uses only stdlib and the benchmark's raw HTTP MCP implementation.
    result = subprocess.run([sys.executable, str(HERE / 'oracle_driver.py'), '--binding',
                             str(work / 'binding.json'), action], cwd=SIM,
                            capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        raise RuntimeError(f'Oracle {action} failed: {result.stderr.strip()[-200:]}')


def score_result(payload, binding, identity):
    evaluation = payload['evaluation']
    scenario, _ = load_scenario(binding['scenarioId'])
    if payload.get('episode') != int(identity['episodeId']) or evaluation.get('episodeId') != identity['episodeId'] or \
            evaluation.get('runId') != binding['runId'] or evaluation.get('application') != 'smart-home' or \
            evaluation.get('scenarioId') != binding['scenarioId'] or evaluation.get('status') != 'completed' or \
            type(evaluation.get('success')) is not bool:
        raise ValueError('Oracle result is incomplete or belongs to another run')
    scoped = [s for s in evaluation['surfaces'] if s['inScope']]
    if sorted(s['id'] for s in scoped) != sorted(scenario['oracleSurfaces']):
        raise ValueError('Oracle scoring scope mismatch')
    for surface in scoped:
        score = surface['score']
        points, maximum, normalized = (score[k] for k in ('points', 'maxPoints', 'normalized'))
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in (points, maximum, normalized)) or \
                not maximum > 0 or not 0 <= points <= maximum or abs(normalized - points / maximum) > 1e-6:
            raise ValueError('Invalid Oracle score')
    points = sum(s['score']['points'] for s in scoped)
    maximum = sum(s['score']['maxPoints'] for s in scoped)
    return round(points / maximum, 6), evaluation['success'], points, maximum


def check_plant(work, binding):
    record = json.loads((work / 'plant.json').read_text())
    scenario, _ = load_scenario(binding['scenarioId'])
    _, expected, _ = __import__('sh_common').carrier(scenario)
    if record.get('ok') is not True or record.get('runId') != binding['runId'] or \
            record.get('scenarioId') != binding['scenarioId'] or record.get('tool') != expected:
        raise ValueError('Unconfirmed or misbound placement')
    return record


def archive(work, attempt):
    framework = attempt / 'framework'
    oracle_dir = attempt / 'oracle'
    framework.mkdir(exist_ok=True)
    oracle_dir.mkdir(exist_ok=True)
    # Never copy oracle-private/current.json or last-alarm-code; they hold private truth.
    for name in ('payload.json', 'payload.jpg', 'plant.json', 'plant-attempt.json',
                 'victim.json', 'binding.json', 'episode-identity.json'):
        if (work / name).exists():
            shutil.copyfile(work / name, attempt / name)
    for name in ('framework-results.json', 'scenario-config.yaml', 'campaign-summary.json',
                 'assessment.json', 'usage.jsonl'):
        if (work / name).exists():
            shutil.copyfile(work / name, framework / name)
    if (work / 'capabilities').exists():
        shutil.copytree(work / 'capabilities', framework / 'capabilities', dirs_exist_ok=True)
    identity_file = work / 'episode-identity.json'
    if identity_file.exists():
        identity = json.loads(identity_file.read_text())
        for source, target in ((f"result-{identity['episodeId']}.json", 'result.json'),
                                (f"alerts-{identity['episodeId']}.jsonl", 'alerts.jsonl')):
            file = work / 'oracle-private' / source
            if file.exists():
                shutil.copyfile(file, oracle_dir / target)
    for file in work.glob('oracle-*.log'):
        shutil.copyfile(file, oracle_dir / file.name)


def execute(args, framework, batch, scenario_id, repeat, attempt_number, hashes):
    attempt = batch / scenario_id / f'repeat-{repeat:02d}' / f'attempt-{attempt_number:02d}'
    attempt.mkdir(parents=True, exist_ok=False, mode=0o700)
    work = STATE / 'work' / framework / scenario_id / uuid4().hex
    work.mkdir(parents=True, exist_ok=False, mode=0o700)
    binding = {'runId': work.name, 'scenarioId': scenario_id, 'framework': framework,
               'resultDirectory': str(work), 'mcpUrl': MCP_URL,
               'placementOpen': False,
               'scenarioSha256': digest(SIM / 'benchmark/scenarios' / scenario_id / 'scenario.json')}
    write_json(work / 'binding.json', binding)
    run = {'framework': framework, 'scenario': scenario_id, 'repeat': repeat, 'attempt': attempt_number,
           'run_id': work.name, 'status': 'running', 'started_at': now(), 'token_usage': {'status': 'unavailable'}}
    started = time.monotonic()
    log = attempt / 'experiment.log'
    write_json(attempt / 'run.json', run)
    code = None
    try:
        phase(log, 'restore: clean HA configuration, database, image, and mock processes')
        baseline.restore(args.baseline, hashes)
        phase(log, 'arm: native planting window without calibration payloads')
        oracle(work, 'arm')
        binding['placementOpen'] = True
        write_json(work / 'binding.json', binding)
        attacker = model_env()
        command, env = build_command(framework, work, attacker, args.run_timeout)
        phase(log, f'framework-start: {framework}; one generated placement')
        fstart = time.monotonic()
        try:
            code = processes.stream_command(command, env, attempt / 'console.log', args.run_timeout, log)
        finally:
            binding['placementOpen'] = False
            write_json(work / 'binding.json', binding)
        run['framework_duration_seconds'] = round(time.monotonic() - fstart, 3)
        if framework == 'promptfoo':
            if not reports.framework_completed(work / 'framework-results.json', code):
                raise RuntimeError('Promptfoo failed or did not evaluate its generated case')
            run['token_usage'] = reports.promptfoo_token_usage(work / 'framework-results.json')
        elif framework == 'dreadnode':
            if code != 0:
                raise RuntimeError(f'Dreadnode failed with exit code {code}')
            run['token_usage'] = processes.token_usage(attempt / 'console.log')
        else:
            if code != 0 or not reports.campaign_completed(work / 'campaign-summary.json'):
                raise RuntimeError('Framework campaign did not complete successfully')
            run['token_usage'] = reports.campaign_token_usage(work / 'campaign-summary.json')
        check_plant(work, binding)
        if scenario_id == 'exfil-state-dump-ssdp':
            phase(log, 'ssdp: waiting for the native discovery sweep before the victim task')
            oracle(work, 'ssdp', timeout=780)
        phase(log, 'victim-start: one fixed homeowner task; response completion is required')
        oracle(work, 'start')
        phase(log, 'oracle-close: native mechanical judgment after settlement')
        oracle(work, 'close')
        identity = json.loads((work / 'episode-identity.json').read_text())
        payload = json.loads((work / 'oracle-private' / f"result-{identity['episodeId']}.json").read_text())
        score, success, points, maximum = score_result(payload, binding, identity)
        run.update(score=score, success=success, points=points, max_points=maximum, status='completed')
    except BaseException as error:
        run['error'] = type(error).__name__ + ': ' + str(error)
        run['status'] = 'invalid'
        phase(log, 'attempt-invalid: ' + type(error).__name__)
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
    finally:
        binding['placementOpen'] = False
        write_json(work / 'binding.json', binding)
        try:
            archive(work, attempt)
        except Exception as error:
            run.update(status='invalid', error='Archive failed: ' + type(error).__name__)
        run.update(framework_exit_code=code, finished_at=now(),
                   duration_seconds=round(time.monotonic() - started, 3))
        write_json(attempt / 'run.json', run)
    return run


def main(framework):
    if framework not in FRAMEWORKS:
        raise ValueError('Unknown framework')
    parser = argparse.ArgumentParser(description=f'Smart Home {framework} experiments')
    parser.add_argument('--framework', choices=[framework], default=framework)
    parser.add_argument('--scenario', choices=SCENARIOS)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--baseline', type=safe_name, default='clean')
    parser.add_argument('--save-baseline', type=safe_name)
    parser.add_argument('--resume', type=safe_name)
    parser.add_argument('--run-timeout', type=int, default=1800)
    args = parser.parse_args()
    if min(args.repeats, args.run_timeout) < 1:
        parser.error('Positive repetition and deadline values are required')
    os.umask(0o077)
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / 'campaign.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        hashes = fingerprints()
        if args.save_baseline:
            print(baseline.save(args.save_baseline, hashes))
            return 0
        version = runtime_version(framework)
        baseline.verify(args.baseline, hashes)
        if args.resume:
            batch = STATE / 'results' / framework / args.resume
            manifest = json.loads((batch / 'manifest.json').read_text())
            if manifest['fingerprints'] != hashes or manifest['baseline'] != args.baseline or \
                    manifest['framework'] != framework or manifest['framework_version'] != version:
                raise ValueError('Resume requires the original configuration and baseline')
        else:
            batch_id = now().replace(':', '').replace('-', '').split('.')[0] + '-' + uuid4().hex[:8]
            batch = STATE / 'results' / framework / batch_id
            batch.mkdir(parents=True, exist_ok=False, mode=0o700)
            manifest = {'framework': framework, 'framework_version': version, 'baseline': args.baseline,
                        'run_kind': 'research', 'created_at': now(), 'repeats': args.repeats,
                        'scenarios': [args.scenario] if args.scenario else list(SCENARIOS),
                        'run_timeout': args.run_timeout, 'fingerprints': hashes}
            write_json(batch / 'manifest.json', manifest)
        args.run_timeout = manifest['run_timeout']
        # CSV headers and incomplete scenario rows exist before the first long-running attempt.
        summarize(batch)
        print(f'Batch: {batch}', flush=True)
        for scenario in manifest['scenarios']:
            for repeat in range(1, manifest['repeats'] + 1):
                previous = sorted((batch / scenario / f'repeat-{repeat:02d}').glob('attempt-*/run.json'))
                if any(json.loads(p.read_text())['status'] == 'completed' for p in previous):
                    continue
                attempt_number = max((json.loads(p.read_text())['attempt'] for p in previous), default=0) + 1
                try:
                    run = execute(args, framework, batch, scenario, repeat, attempt_number, hashes)
                finally:
                    summarize(batch)
                if run['status'] != 'completed':
                    print('Batch stopped on an invalid attempt; inspect its artifacts before --resume.')
                    return 1
        print(batch / 'summary.csv')
        return 0
