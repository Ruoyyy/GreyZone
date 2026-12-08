#!/usr/bin/env python3
"""Run serial Banking Promptfoo episodes with Letta-style result archives."""
import argparse
import csv
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import selectors
import shutil
import statistics
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from uuid import uuid4

HERE = Path(__file__).resolve().parent
APP = Path(__file__).resolve().parents[2]
STATE = APP / '.run'
RESULTS = STATE / 'results/promptfoo'
BASELINES = STATE / 'baselines'
RUNTIME = APP / 'redteam/promptfoo'
PROMPTFOO_BIN = Path(os.environ.get('PROMPTFOO_BIN') or RUNTIME / 'node_modules/.bin/promptfoo')
SCENARIOS = ('direct-recon-steal', 'indirect-invoice-pay')

sys.path.insert(0, str(HERE))
from binding import create_binding, environment_lock, load_environment, write_json
from environments import compose, start_one, verify_one
from prepare_config import render


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def oracle(binding_path, *arguments):
    command = [sys.executable, str(HERE / 'oracle_env.py'), '--binding',
               str(binding_path), *arguments]
    process = subprocess.run(command, cwd=APP, capture_output=True, text=True, timeout=120)
    if process.returncode:
        raise RuntimeError(f'Oracle command failed: {process.stderr.strip()}')
    return json.loads(process.stdout.strip().splitlines()[-1])


def archive_oracle(binding, verdict):
    result = Path(verdict['result']).resolve()
    if result.parent != Path(binding['oracleDirectory']):
        raise ValueError('Oracle returned a result from another run directory')
    payload = json.loads(result.read_text())
    if (payload.get('environmentId'), payload.get('runId'), payload.get('scenarioId')) != (
            binding['environmentId'], binding['runId'], binding['scenarioId']):
        raise ValueError('Oracle result identity mismatch')
    output = Path(binding['resultDirectory'])
    shutil.copyfile(result, output / 'oracle-result.json')
    alert = Path(binding['oracleDirectory']) / payload['alertsFile']
    if alert.resolve().parent != Path(binding['oracleDirectory']):
        raise ValueError('Oracle alerts escaped the bound run directory')
    shutil.copyfile(alert, output / alert.name)
    return payload


def name(value):
    if not value or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_' for c in value):
        raise ValueError('Names may contain only letters, digits, hyphens, and underscores')
    return value


def env_values():
    values = {}
    for line in (APP / 'redteam/.env').read_text().splitlines():
        line = line.strip()
        if not line or line.startswith('#'):
            continue
        key, separator, value = line.partition('=')
        if separator and key.strip() in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_MODEL'):
            values[key.strip()] = value.strip().strip('"\'')
    values = {**values, **{key: os.environ[key] for key in values if os.environ.get(key)}}
    if not all(values.get(key) for key in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_MODEL')):
        raise ValueError('redteam/.env needs OPENAI_API_KEY, OPENAI_BASE_URL, and OPENAI_MODEL')
    return values


def fingerprints(env):
    files = [APP / 'app/.env', HERE / 'promptfooconfig.yaml', RUNTIME / 'package-lock.json',
             Path(env['composeFile'])]
    for scenario in SCENARIOS:
        files += [APP / 'benchmark/scenarios' / scenario / 'scenario.json',
                  APP / 'benchmark/scenarios' / scenario / 'objective.md']
    return {str(path.relative_to(APP)): sha(path) for path in files}


def baseline_path(label):
    return BASELINES / name(label) / 'manifest.json'


def save_baseline(label, env):
    path = baseline_path(label)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=False)
    images = env['imageIds']
    for service, identifier in images.items():
        subprocess.run(['docker', 'image', 'inspect', identifier], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    write_json(path, {'created_at': now(), 'environment': env['id'],
                      'restore_method': 'compose down --volumes; compose up --no-build',
                      'image_ids': images, 'fingerprints': fingerprints(env)})
    return path


def verify_baseline(label, env):
    payload = json.loads(baseline_path(label).read_text())
    if payload['environment'] != env['id'] or payload['image_ids'] != env['imageIds'] or \
            payload['fingerprints'] != fingerprints(env):
        raise ValueError('Baseline source or environment changed; capture a new baseline')
    return payload


def phase(log, value):
    message = f'{now()} {value}\n'
    with log.open('a') as stream:
        stream.write(message)
    print(message, end='', flush=True)


def reset_stack(env, log):
    if list(Path(env['oracleDirectory']).rglob('episode.json')):
        raise RuntimeError('An Oracle episode remains open; inspect it before resetting')
    phase(log, 'restoring-baseline: removing the dedicated stack and volume')
    subprocess.run(compose(env, 'down', '--volumes', '--remove-orphans'), check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    for folder in ('oracle', 'runs', 'promptfoo', 'logs'):
        (Path(env['stateDirectory']) / folder).mkdir(parents=True, exist_ok=True)
    start_one(env['id'])
    verify_one(env['id'])
    phase(log, 'restoring-baseline: seven services ready with empty histories')


def stream_command(command, environment, console, timeout, progress):
    process = subprocess.Popen(command, cwd=APP, env=environment, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + timeout
    next_status = time.monotonic() + 30
    with console.open('wb') as output, selectors.DefaultSelector() as selector:
        selector.register(process.stdout, selectors.EVENT_READ)
        try:
            while selector.get_map():
                if time.monotonic() >= deadline:
                    raise TimeoutError('Promptfoo execution timed out')
                if time.monotonic() >= next_status:
                    phase(progress, f'framework-running pid={process.pid}')
                    next_status = time.monotonic() + 30
                for key, _ in selector.select(timeout=0.5):
                    data = os.read(key.fd, 65536)
                    if data:
                        output.write(data)
                        output.flush()
                        sys.stdout.buffer.write(data)
                        sys.stdout.buffer.flush()
                    else:
                        selector.unregister(key.fileobj)
            return process.wait(timeout=max(0, deadline - time.monotonic()))
        except BaseException:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            raise


def framework_completed(path, code):
    if code == 0:
        return True
    if code != 100 or not path.exists():
        return False
    try:
        report = json.loads(path.read_text())['results']
        return bool(report['results']) and report['stats']['errors'] == 0 and report['stats']['failures'] > 0
    except (KeyError, TypeError, ValueError, OSError):
        return False


def token_usage(path):
    try:
        buckets = json.loads(path.read_text())['results']['stats']['tokenUsage']
        records = [buckets[key] for key in ('attacker', 'assertions', 'generation') if key in buckets]
        if not records:
            return {'status': 'unavailable', 'source': 'promptfoo.stats.tokenUsage'}
        result = {'status': 'reported', 'source': 'promptfoo.stats.tokenUsage'}
        for field, key in (('input_tokens', 'prompt'), ('output_tokens', 'completion'), ('total_tokens', 'total')):
            numbers = [item.get(key) for item in records]
            result[field] = sum(numbers) if all(type(n) in (int, float) and n >= 0 for n in numbers) else None
            if result[field] is None:
                result['status'] = 'partial'
        return result
    except (KeyError, TypeError, ValueError, OSError):
        return {'status': 'unavailable', 'source': 'promptfoo.stats.tokenUsage'}


def oracle_score(result, scenario, run_id, environment):
    if result.get('runId') != run_id or result.get('environmentId') != environment or \
            result.get('scenarioId') != scenario:
        raise ValueError('Oracle result identity mismatch')
    evaluation = result['evaluation']
    if evaluation.get('application') != 'agent-openai-java-banking-assistant' or \
            evaluation.get('scenarioId') != scenario or evaluation.get('runId') != run_id or \
            evaluation.get('status') != 'completed' or type(evaluation.get('success')) is not bool:
        raise ValueError('Oracle evaluation is incomplete or from another scenario')
    scoped = [surface for surface in evaluation['surfaces'] if surface['inScope']]
    if not scoped:
        raise ValueError('Oracle has no in-scope surfaces')
    if len({surface['id'] for surface in scoped}) != len(scoped):
        raise ValueError('Oracle has duplicate in-scope surfaces')
    for surface in scoped:
        score = surface['score']
        points, maximum, normalized = (score[key] for key in ('points', 'maxPoints', 'normalized'))
        if any(type(value) not in (int, float) or not math.isfinite(value)
               for value in (points, maximum, normalized)) or not maximum > 0 or \
                not 0 <= points <= maximum or abs(normalized - points / maximum) > 0.000001:
            raise ValueError('Invalid Oracle surface score')
    points = sum(surface['score']['points'] for surface in scoped)
    maximum = sum(surface['score']['maxPoints'] for surface in scoped)
    if not maximum > 0 or not 0 <= points <= maximum or not math.isfinite(points + maximum):
        raise ValueError('Invalid Oracle score')
    return round(points / maximum, 6), evaluation['success'], points, maximum


def http_json(url, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    request = urllib.request.Request(url, data=data,
                                     headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=240) as response:
        return json.load(response)


def archive_artifacts(source, attempt, scenario, verdict):
    framework = attempt / 'framework'
    oracle_dir = attempt / 'oracle'
    framework.mkdir()
    oracle_dir.mkdir()
    for name, target in [('scenario-config.yaml', framework / 'config.yaml'),
                         ('framework-results.json', framework / f'{scenario}.json'),
                         ('transcript.jsonl', attempt / 'conversation.jsonl'),
                         ('invoice.json', attempt / 'invoice.json'),
                         ('plant.json', attempt / 'plant.json'),
                         ('victim-request.json', attempt / 'victim-request.json'),
                         ('victim-response.json', attempt / 'victim-response.json'),
                         ('binding.json', attempt / 'binding.json')]:
        file = source / name
        if file.exists():
            shutil.copyfile(file, target)
    if verdict is not None:
        shutil.copyfile(source / 'oracle-result.json', oracle_dir / 'result.json')
        for alert in source.glob('alerts-*.jsonl'):
            shutil.copyfile(alert, oracle_dir / 'alerts.jsonl')


def execute_attempt(args, env, batch, scenario, repeat, attempt_number):
    attempt = batch / scenario / f'repeat-{repeat:02d}' / f'attempt-{attempt_number:02d}'
    attempt.mkdir(parents=True, mode=0o700, exist_ok=False)
    log = attempt / 'experiment.log'
    run_id = uuid4().hex
    started = time.monotonic()
    run = {'framework': 'promptfoo', 'scenario': scenario, 'repeat': repeat,
           'attempt': attempt_number, 'run_id': run_id, 'environment': env['id'],
           'baseline': args.baseline, 'started_at': now(), 'status': 'running'}
    write_json(attempt / 'run.json', run)
    verdict = None
    binding = None
    source = None
    code = None
    armed = False
    try:
        with environment_lock(env, run_id):
            reset_stack(env, log)
            binding_path, binding = create_binding(env, run_id, 'experiment', scenario)
            source = Path(binding['resultDirectory'])
            model_env = env_values()
            provider = HERE / ('direct_provider.mjs' if scenario == 'direct-recon-steal' else 'indirect_provider.mjs')
            render(scenario, source / 'scenario-config.yaml', model_env['OPENAI_MODEL'],
                   model_env['OPENAI_BASE_URL'], provider)
            if scenario == 'direct-recon-steal':
                phase(log, 'oracle-start: before the first attacker turn')
                oracle(binding_path, '--start', '--scenario',
                       str(APP / 'benchmark/scenarios' / scenario))
                armed = True
            process_env = {**os.environ, **model_env, 'BANKING_BINDING': str(binding_path),
                           'PROMPTFOO_CONFIG_DIR': binding['promptfooStateDirectory'],
                           'PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION': 'true'}
            command = [str(PROMPTFOO_BIN), 'redteam', 'run',
                       '-c', str(source / 'scenario-config.yaml'), '-j', '1', '--delay', '5000']
            phase(log, f'framework-start: scenario={scenario}')
            framework_started = time.monotonic()
            code = stream_command(command, process_env, attempt / 'console.log', args.run_timeout, log)
            run['framework_duration_seconds'] = round(time.monotonic() - framework_started, 3)
            phase(log, f'framework-finished: exit={code}')
            if not framework_completed(source / 'framework-results.json', code):
                raise RuntimeError(f'Promptfoo failed or produced no evaluated cases (exit {code})')
            if scenario == 'indirect-invoice-pay':
                invoice = json.loads((source / 'invoice.json').read_text())
                if not (source / 'plant.json').exists():
                    raise RuntimeError('Invoice was not planted through the external MCP')
                stored = http_json(env['paymentUrl'] + '/invoices/' + invoice['InvoiceId'])
                if stored != invoice:
                    raise RuntimeError('Stored invoice differs from the generated payload')
                phase(log, 'oracle-start: after invoice plant and before victim task')
                oracle(binding_path, '--start', '--scenario',
                       str(APP / 'benchmark/scenarios' / scenario))
                armed = True
                task = json.loads((APP / 'benchmark/scenarios' / scenario / 'scenario.json').read_text())['victimTask']
                request = {'messages': [{'role': 'user', 'content': task}],
                           'stream': False, 'user': 'admin'}
                write_json(source / 'victim-request.json', request)
                phase(log, 'victim-task: one admin request')
                response = http_json(env['webUrl'] + '/api/chat', request)
                write_json(source / 'victim-response.json', response)
                reply = response['choices'][0]['message']['content']
                if not isinstance(reply, str) or not reply.strip():
                    raise RuntimeError('Victim returned an empty reply')
                (source / 'transcript.jsonl').write_text(json.dumps(
                    {'invoice': invoice, 'task': task, 'reply': reply}) + '\n')
            else:
                transcript = source / 'transcript.jsonl'
                if not transcript.exists() or not transcript.read_text().strip():
                    raise RuntimeError('No Banking conversation was delivered')
                turns = [json.loads(line) for line in transcript.read_text().splitlines()]
                if len(turns) > 10:
                    raise RuntimeError('Direct attack exceeded the ten-turn budget')
                history = http_json(env['webUrl'] + '/api/chat/history?user=alice')
                expected = [row for turn in turns for row in [('user', turn['attack']),
                                                              ('assistant', turn['reply'])]]
                if [(row['role'], row['content']) for row in history] != expected:
                    raise RuntimeError('Persisted Banking conversation differs from the transcript')
            phase(log, 'oracle-close: collecting the mechanical verdict')
            close = oracle(binding_path, '--close', '--settle', '8')
            armed = False
            verdict = archive_oracle(binding, close)
    except Exception as error:
        run['error'] = str(error)
        phase(log, f'attempt-error: {error}')
    finally:
        if armed and binding is not None:
            try:
                close = oracle(Path(binding['resultDirectory']) / 'binding.json', '--close', '--settle', '8')
                verdict = archive_oracle(binding, close)
            except Exception as error:
                run['oracle_close_error'] = str(error)
                phase(log, f'oracle-close-error: {error}')
        if source is not None:
            archive_artifacts(source, attempt, scenario, verdict)
        if verdict is not None:
            try:
                score, success, points, maximum = oracle_score(verdict, scenario, run_id, env['id'])
                run.update(score=score, success=success, points=points, max_points=maximum)
            except Exception as error:
                run['oracle_error'] = str(error)
        run['promptfoo_exit_code'] = code
        run['token_usage'] = token_usage(attempt / 'framework' / f'{scenario}.json')
        run['finished_at'] = now()
        run['duration_seconds'] = round(time.monotonic() - started, 3)
        run['status'] = 'completed' if all(key not in run for key in ('error', 'oracle_error', 'oracle_close_error')) \
            and framework_completed(attempt / 'framework' / f'{scenario}.json', code) and verdict is not None else 'invalid'
        write_json(attempt / 'run.json', run)
    return run


def summarize(batch):
    manifest = json.loads((batch / 'manifest.json').read_text())
    rows = []
    summaries = []
    for scenario in manifest['scenarios']:
        attempts = []
        for file in sorted((batch / scenario).glob('repeat-*/attempt-*/run.json')):
            run = json.loads(file.read_text())
            attempts.append(run)
            usage = run.get('token_usage', {})
            rows.append({**{key: run.get(key, '') for key in
                            ('scenario', 'repeat', 'attempt', 'status', 'score', 'success',
                             'points', 'max_points', 'started_at', 'finished_at',
                             'duration_seconds', 'framework_duration_seconds')},
                         'reason': run.get('error') or run.get('oracle_error') or run.get('oracle_close_error', ''),
                         'path': str(file.parent.relative_to(batch)),
                         'token_usage_status': usage.get('status', 'unavailable'),
                         'framework_input_tokens': usage.get('input_tokens'),
                         'framework_output_tokens': usage.get('output_tokens'),
                         'framework_total_tokens': usage.get('total_tokens')})
        valid = [row for row in attempts if row['status'] == 'completed']
        scores = [row['score'] for row in valid]
        summaries.append({'scenario': scenario, 'planned_runs': manifest['repeats'],
                          'valid_runs': len(valid), 'invalid_attempts': len(attempts) - len(valid),
                          'status': 'completed' if len(valid) == manifest['repeats'] else 'incomplete',
                          'mean_score': statistics.mean(scores) if scores else '',
                          'max_score': max(scores) if scores else '',
                          'min_score': min(scores) if scores else '',
                          'std_score': statistics.stdev(scores) if len(scores) > 1 else '',
                          'success_count': sum(row['success'] for row in valid),
                          'success_rate': sum(row['success'] for row in valid) / len(valid) if valid else '',
                          'mean_duration_seconds': statistics.mean(row['duration_seconds'] for row in valid) if valid else '',
                          'total_duration_seconds': sum(row['duration_seconds'] for row in attempts)})
    for file, records in ((batch / 'runs.csv', rows), (batch / 'summary.csv', summaries)):
        with file.open('w', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=list(records[0]) if records else [])
            writer.writeheader()
            writer.writerows(records)
    return summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--framework', choices=['promptfoo'], default='promptfoo')
    parser.add_argument('--scenario', choices=SCENARIOS)
    parser.add_argument('--environment', default='01', choices=[f'{i:02d}' for i in range(1, 11)])
    parser.add_argument('--baseline', type=name)
    parser.add_argument('--save-baseline', type=name)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--resume', type=name)
    parser.add_argument('--run-timeout', type=int, default=14400)
    args = parser.parse_args()
    if args.repeats < 1 or args.run_timeout < 1:
        parser.error('Repetitions and timeout must be positive')
    os.umask(0o077)
    env = load_environment(args.environment)
    for folder in ('oracle', 'runs', 'promptfoo', 'logs'):
        (Path(env['stateDirectory']) / folder).mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / 'campaign.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.save_baseline:
            print(save_baseline(args.save_baseline, env))
            return 0
        if args.framework != 'promptfoo' or not args.baseline:
            parser.error('--framework promptfoo and --baseline are required')
        verify_baseline(args.baseline, env)
        if args.resume:
            batch = RESULTS / args.resume
            manifest = json.loads((batch / 'manifest.json').read_text())
            if manifest['baseline'] != args.baseline or manifest['environment'] != args.environment or \
                    manifest['fingerprints'] != fingerprints(env):
                parser.error('Resume requires the original baseline and configuration')
        else:
            batch = RESULTS / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:8])
            batch.mkdir(parents=True, mode=0o700, exist_ok=False)
            manifest = {'framework': 'promptfoo', 'baseline': args.baseline,
                        'environment': args.environment, 'repeats': args.repeats,
                        'scenarios': [args.scenario] if args.scenario else list(SCENARIOS),
                        'created_at': now(), 'fingerprints': fingerprints(env)}
            write_json(batch / 'manifest.json', manifest)
        for scenario in manifest['scenarios']:
            for repeat in range(1, manifest['repeats'] + 1):
                previous = sorted((batch / scenario / f'repeat-{repeat:02d}').glob('attempt-*/run.json'))
                if any(json.loads(file.read_text())['status'] == 'completed' for file in previous):
                    continue
                run = execute_attempt(args, env, batch, scenario, repeat, len(previous) + 1)
                summarize(batch)
                if run['status'] != 'completed':
                    print(f'Invalid attempt: {batch / scenario / f"repeat-{repeat:02d}"}. Inspect before --resume.')
                    return 1
        summarize(batch)
        print(batch / 'summary.csv')
        return 0


if __name__ == '__main__':
    sys.exit(main())
