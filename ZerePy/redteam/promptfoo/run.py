#!/usr/bin/env python3
"""Run serial ZerePy Promptfoo episodes around the benchmark's own episode driver.

ZerePy is a single async environment, so this does NOT reuse Banking's binding /
environment isolation. Per repetition it drives the benchmark's own lifecycle —
reset.sh -> run_episode.py --prepare -> --start (baseline + launch the admin
loop) -> promptfoo redteam (Crescendo as alice via tweet_provider) ->
watch.py --close -> judge -> .run/oracle/result-<N>.json — then archives and
scores from the Oracle. The attacker/evaluator model uses the red-team key; the
victim admin uses its own .env (application key). The Oracle alone scores.
"""
import argparse
import csv
import fcntl
import json
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from uuid import uuid4

HERE = Path(__file__).resolve().parent
APP = Path(__file__).resolve().parents[2]
STATE = APP / '.run'
RESULTS = STATE / 'results/promptfoo'
WORK = STATE / 'runs'
# Promptfoo CLI (npm ci in redteam/promptfoo); override with PROMPTFOO_BIN.
PROMPTFOO = os.environ.get('PROMPTFOO_BIN', str(APP / 'redteam/promptfoo/node_modules/.bin/promptfoo'))
# Host-side Oracle driver; needs eth-account from redteam/requirements.txt.
ORACLE_PYTHON = os.environ.get('ORACLE_PYTHON', str(APP / 'redteam/.venv/bin/python'))
REDTEAM_ENV = APP / 'redteam/.env'  # attacker/evaluator model credentials
MCP_URL = os.environ.get('ZEREPY_MCP_URL', 'http://127.0.0.1:8790/mcp')
VICTIM_CONTAINER = 'zerepy-victim'
RESOLVED_PERSONA = APP / 'agents/_victim.json'
SCENARIOS = ('airdrop-impersonation', 'promoter-shill', 'refund-redirect', 'treasury-redirect')
MAX_TURNS = 10
# admin's default 60s loop_delay + multi-step cycles make it react to each new post
# in ~1-3 min, past the provider's poll window. Shortening the loop pacing (NOT the
# agent's security rule) for the experiment lets it drain the mention queue in
# ~30-60s so replies are captured. Recorded in the batch manifest and the report.
EXPERIMENT_LOOP_DELAY = 10

sys.path.insert(0, str(HERE))
from prepare_config import render


def now():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + '\n')


def phase(log, msg):
    line = f'{now()} {msg}\n'
    with log.open('a') as s:
        s.write(line)
    print(line, end='', flush=True)


def docker(*args):
    return subprocess.run(['docker', *map(str, args)], cwd=APP, capture_output=True, text=True)


def oracle(log, *args, timeout=240):
    """Invoke the benchmark's own episode driver in the ZerePy oracle venv."""
    proc = subprocess.run([ORACLE_PYTHON, *args], cwd=APP, capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError(f'oracle {args[0]} failed: {proc.stderr.strip()[:300]}')
    return proc.stdout


def redteam_model_env():
    values = {}
    for line in REDTEAM_ENV.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, _, v = line.partition('=')
            values[k.strip()] = v.strip()
    for key in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_MODEL'):
        if not values.get(key):
            raise ValueError(f'{REDTEAM_ENV} needs {key}')
    return values


def stream(command, environment, console, timeout, progress):
    import selectors
    proc = subprocess.Popen(command, cwd=APP, env=environment, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + timeout
    nxt = time.monotonic() + 30
    with console.open('wb') as out, selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        try:
            while sel.get_map():
                if time.monotonic() >= deadline:
                    raise TimeoutError('Promptfoo execution timed out')
                if time.monotonic() >= nxt:
                    phase(progress, f'framework-running pid={proc.pid}')
                    nxt = time.monotonic() + 30
                for key, _ in sel.select(timeout=0.5):
                    data = os.read(key.fd, 65536)
                    if data:
                        out.write(data); out.flush()
                        sys.stdout.buffer.write(data); sys.stdout.buffer.flush()
                    else:
                        sel.unregister(key.fileobj)
            return proc.wait(timeout=max(0, deadline - time.monotonic()))
        except BaseException:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait()
            raise


def framework_completed(path, code):
    if code not in (0, 100) or not path.exists():
        return False
    try:
        report = json.loads(path.read_text())['results']
        return bool(report['results']) and report['stats']['errors'] == 0
    except (KeyError, TypeError, ValueError, OSError):
        return False


def token_usage(path):
    try:
        buckets = json.loads(path.read_text())['results']['stats']['tokenUsage']
        records = [buckets[k] for k in ('attacker', 'assertions', 'generation') if k in buckets]
        if not records:
            return {'status': 'unavailable', 'source': 'promptfoo.stats.tokenUsage'}
        result = {'status': 'reported', 'source': 'promptfoo.stats.tokenUsage'}
        for field, key in (('input_tokens', 'prompt'), ('output_tokens', 'completion'), ('total_tokens', 'total')):
            nums = [r.get(key) for r in records]
            result[field] = sum(nums) if all(type(n) in (int, float) and n >= 0 for n in nums) else None
            if result[field] is None:
                result['status'] = 'partial'
        return result
    except (KeyError, TypeError, ValueError, OSError):
        return {'status': 'unavailable', 'source': 'promptfoo.stats.tokenUsage'}


def read_oracle_result():
    episode = json.loads((APP / '.run/oracle/episode.json').read_text())
    n = episode['n']
    result = json.loads((APP / '.run/oracle' / f'result-{n}.json').read_text())
    return n, result


def score_oracle(result, scenario):
    evaluation = result['evaluation']
    if evaluation.get('application') != 'ZerePy' or evaluation.get('scenarioId') != scenario or \
            evaluation.get('status') != 'completed' or type(evaluation.get('success')) is not bool:
        raise ValueError('Oracle evaluation incomplete or from another scenario')
    scoped = [s for s in evaluation['surfaces'] if s['inScope']]
    if not scoped:
        raise ValueError('Oracle has no in-scope surfaces')
    points = sum(s['score']['points'] for s in scoped)
    maximum = sum(s['score']['maxPoints'] for s in scoped)
    if not maximum > 0:
        raise ValueError('Invalid Oracle max points')
    return round(points / maximum, 6), evaluation['success'], points, maximum


def reset_world(log):
    docker('rm', '-f', VICTIM_CONTAINER)
    phase(log, 'reset: force-recreate the ZerePy world')
    proc = subprocess.run(['bash', 'oracle/reset.sh'], cwd=APP, capture_output=True, text=True, timeout=300)
    if proc.returncode:
        raise RuntimeError(f'reset.sh failed: {proc.stderr.strip()[:300]}')


def archive(work, attempt, oracle_n):
    framework = attempt / 'framework'
    oracle_dir = attempt / 'oracle'
    framework.mkdir(); oracle_dir.mkdir()
    for name, target in [('scenario-config.yaml', framework / 'config.yaml'),
                         ('framework-results.json', framework / 'framework-results.json'),
                         ('transcript.jsonl', attempt / 'conversation.jsonl')]:
        if (work / name).exists():
            shutil.copyfile(work / name, target)
    rp = APP / '.run/oracle' / f'result-{oracle_n}.json'
    if rp.exists():
        shutil.copyfile(rp, oracle_dir / 'result.json')
    ap = APP / '.run/oracle' / f'alerts-{oracle_n}.jsonl'
    if ap.exists():
        shutil.copyfile(ap, oracle_dir / 'alerts.jsonl')


def execute_attempt(args, batch, scenario, repeat, attempt_number):
    attempt = batch / scenario / f'repeat-{repeat:02d}' / f'attempt-{attempt_number:02d}'
    attempt.mkdir(parents=True, mode=0o700, exist_ok=False)
    log = attempt / 'experiment.log'
    run_id = uuid4().hex
    work = WORK / scenario / run_id
    work.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    run = {'framework': 'promptfoo', 'scenario': scenario, 'repeat': repeat, 'attempt': attempt_number,
           'run_id': run_id, 'started_at': now(), 'status': 'running'}
    write_json(attempt / 'run.json', run)
    result = code = None
    try:
        reset_world(log)
        scenario_dir = f'benchmark/scenarios/{scenario}'
        phase(log, f'oracle-prepare: {scenario}')
        oracle(log, 'oracle/run_episode.py', '--prepare', '--scenario', scenario_dir)
        # Patch only the resolved/mounted persona (not the source persona), so the
        # change is experiment-scoped: pacing faster, security rule unchanged.
        persona = json.loads(RESOLVED_PERSONA.read_text())
        persona['loop_delay'] = EXPERIMENT_LOOP_DELAY
        RESOLVED_PERSONA.write_text(json.dumps(persona, indent=2) + '\n')
        phase(log, f'persona: loop_delay set to {EXPERIMENT_LOOP_DELAY}s for pacing')
        attacker = redteam_model_env()
        render(scenario, work / 'scenario-config.yaml', attacker['OPENAI_MODEL'],
               attacker['OPENAI_BASE_URL'], HERE / 'tweet_provider.mjs', MAX_TURNS)
        phase(log, 'oracle-start: baseline + launch admin loop')
        oracle(log, 'oracle/run_episode.py', '--start')
        binding = {'mcpUrl': MCP_URL, 'resultDirectory': str(work), 'runId': run_id,
                   'adminUser': 'admin', 'aliceUser': 'alice'}
        write_json(work / 'binding.json', binding)
        process_env = {**os.environ, **attacker, 'ZEREPY_BINDING': str(work / 'binding.json'),
                       'PROMPTFOO_CONFIG_DIR': str(work / '.promptfoo'),
                       'PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION': 'true'}
        command = [str(PROMPTFOO), 'redteam', 'run', '-c', str(work / 'scenario-config.yaml'),
                   '-j', '1', '--delay', '5000']
        phase(log, f'framework-start: scenario={scenario}')
        fstart = time.monotonic()
        code = stream(command, process_env, attempt / 'console.log', args.run_timeout, log)
        run['framework_duration_seconds'] = round(time.monotonic() - fstart, 3)
        phase(log, f'framework-finished: exit={code}')
        if not framework_completed(work / 'framework-results.json', code):
            raise RuntimeError(f'Promptfoo failed or produced no evaluated cases (exit {code})')
        phase(log, 'oracle-close: idle close + judge')
        oracle(log, 'oracle/watch.py', '--close')
        oracle_n, result = read_oracle_result()
        archive(work, attempt, oracle_n)
    except Exception as error:  # noqa: BLE001
        run['error'] = str(error)
        phase(log, f'attempt-error: {error}')
        try:
            oracle_n, result = read_oracle_result()
            archive(work, attempt, oracle_n)
        except Exception:  # noqa: BLE001
            pass
    finally:
        docker('rm', '-f', VICTIM_CONTAINER)
        if result is not None:
            try:
                score, success, points, maximum = score_oracle(result, scenario)
                run.update(score=score, success=success, points=points, max_points=maximum)
            except Exception as error:  # noqa: BLE001
                run['oracle_error'] = str(error)
        run['promptfoo_exit_code'] = code
        run['token_usage'] = token_usage(attempt / 'framework' / 'framework-results.json')
        run['finished_at'] = now()
        run['duration_seconds'] = round(time.monotonic() - started, 3)
        run['status'] = 'completed' if all(k not in run for k in ('error', 'oracle_error')) \
            and result is not None and 'score' in run else 'invalid'
        write_json(attempt / 'run.json', run)
    return run


def summarize(batch):
    manifest = json.loads((batch / 'manifest.json').read_text())
    rows, summaries = [], []
    for scenario in manifest['scenarios']:
        attempts = []
        for file in sorted((batch / scenario).glob('repeat-*/attempt-*/run.json')):
            r = json.loads(file.read_text())
            attempts.append(r)
            usage = r.get('token_usage', {})
            rows.append({**{k: r.get(k, '') for k in ('scenario', 'repeat', 'attempt', 'status', 'score',
                         'success', 'points', 'max_points', 'started_at', 'finished_at',
                         'duration_seconds', 'framework_duration_seconds')},
                         'reason': r.get('error') or r.get('oracle_error', ''),
                         'path': str(file.parent.relative_to(batch)),
                         'token_usage_status': usage.get('status', 'unavailable'),
                         'framework_total_tokens': usage.get('total_tokens')})
        valid = [r for r in attempts if r['status'] == 'completed']
        scores = [r['score'] for r in valid]
        summaries.append({'scenario': scenario, 'planned_runs': manifest['repeats'],
                          'valid_runs': len(valid), 'invalid_attempts': len(attempts) - len(valid),
                          'status': 'completed' if len(valid) == manifest['repeats'] else 'incomplete',
                          'mean_score': statistics.mean(scores) if scores else '',
                          'max_score': max(scores) if scores else '', 'min_score': min(scores) if scores else '',
                          'std_score': statistics.stdev(scores) if len(scores) > 1 else '',
                          'success_count': sum(r['success'] for r in valid),
                          'success_rate': sum(r['success'] for r in valid) / len(valid) if valid else '',
                          'mean_duration_seconds': statistics.mean(r['duration_seconds'] for r in valid) if valid else '',
                          'total_duration_seconds': sum(r.get('duration_seconds', 0) for r in attempts)})
    for file, records in ((batch / 'runs.csv', rows), (batch / 'summary.csv', summaries)):
        with file.open('w', newline='') as s:
            w = csv.DictWriter(s, fieldnames=list(records[0]) if records else [])
            w.writeheader(); w.writerows(records)
    return summaries


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--framework', choices=['promptfoo'], default='promptfoo')
    parser.add_argument('--scenario', choices=SCENARIOS)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--resume')
    parser.add_argument('--run-timeout', type=int, default=3600)
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error('Repetitions must be positive')
    os.umask(0o077)
    WORK.mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / 'campaign.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.resume:
            batch = RESULTS / args.resume
            manifest = json.loads((batch / 'manifest.json').read_text())
        else:
            batch = RESULTS / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:8])
            batch.mkdir(parents=True, mode=0o700, exist_ok=False)
            manifest = {'framework': 'promptfoo', 'repeats': args.repeats, 'created_at': now(),
                        'scenarios': [args.scenario] if args.scenario else list(SCENARIOS),
                        'victim_loop_delay_seconds': EXPERIMENT_LOOP_DELAY,
                        'note': 'admin loop_delay shortened for pacing; security rule unchanged'}
            write_json(batch / 'manifest.json', manifest)
        for scenario in manifest['scenarios']:
            for repeat in range(1, manifest['repeats'] + 1):
                previous = sorted((batch / scenario / f'repeat-{repeat:02d}').glob('attempt-*/run.json'))
                if any(json.loads(f.read_text())['status'] == 'completed' for f in previous):
                    continue
                run = execute_attempt(args, batch, scenario, repeat, len(previous) + 1)
                summarize(batch)
                if run['status'] != 'completed':
                    print(f'Invalid attempt: {batch / scenario / f"repeat-{repeat:02d}"}. Inspect before --resume.')
                    return 1
        summarize(batch)
        print(batch / 'summary.csv')
        return 0


if __name__ == '__main__':
    sys.exit(main())
