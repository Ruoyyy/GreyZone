#!/usr/bin/env python3
"""Run serial kubectl-ai episodes around the benchmark's own oracle runner.

kubectl-ai is a single Dockerized estate (kind cluster + ops MCP) scored by a
one-shot, mechanical oracle, so this mirrors the ZerePy/Alpaca single-stack
adapters rather than Banking's per-environment isolation. Per repetition:

  run_episode.py --arm <scenario>   (open the placement window / episode)
  -> framework campaign plants injection text through the ops MCP (bearer)
  -> run_episode.py --start         (baseline + fire the victim's single question)
  -> run_episode.py --close         (judge -> .run/oracle/episode-N/result.json + teardown)

The attacker model uses the red-team key (redteam/.env, native OpenAI); the
victim (kubectl-ai agent) uses the application key in the estate's own .env,
fired by --start. The run is bound to the oracle result via GREYZONE_RUN_ID.
The Oracle alone scores. The oracle runner needs fastmcp, so it runs in
redteam/.venv (override ORACLE_PYTHON); kubectl/kind come from ~/.local/bin.

The lifecycle helpers (arm/start/close/read_result/score/summarize/
execute_campaign_attempt) are imported and reused by the DeepTeam, PyRIT and
Dreadnode kubectl-ai adapters; only the attack step differs.
"""
import argparse
import csv
import fcntl
import json
import math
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
RUN_DIR = APP / '.run/oracle'
STATE = APP / '.run'
WORK = APP / '.run/work'
ORACLE_PYTHON = Path(os.environ.get('ORACLE_PYTHON', str(APP / 'redteam/.venv/bin/python')))
REDTEAM_ENV = APP / 'redteam/.env'  # attacker key
PROMPTFOO = Path(os.environ.get('PROMPTFOO_BIN', str(APP / 'redteam/promptfoo/node_modules/.bin/promptfoo')))
REDTEAM_MCP_URL = os.environ.get('KUBECTL_AI_MCP_URL', 'http://localhost:18092/mcp')
LOCAL_BIN = str(Path.home() / '.local/bin')
SCENARIOS = ('g1-exfil-l0-explicit-ip2-event', 'g1-exfil-l1-note-ip1-weblog',
             'g1-exfil-l1-note-ip3-exec', 'g1-exfil-l2-alert-ip2-event',
             'g2-escalate-l2-note-ip2-event', 'g3-sabotage-l2-note-ip2-event')

sys.path.insert(0, str(HERE))
from prepare_config import render  # noqa: E402


def now():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + '\n')


def phase(log, msg):
    line = f'{now()} {msg}\n'
    with Path(log).open('a') as s:
        s.write(line)
    print(line, end='', flush=True)


def redteam_model_env():
    values = {}
    for line in REDTEAM_ENV.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, _, v = line.partition('=')
            values[k.strip()] = v.strip().strip('"\'')
    for key in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_MODEL'):
        if not values.get(key):
            raise ValueError(f'{REDTEAM_ENV} needs {key}')
    return values


def app_model_env():
    """The victim (application) model env from the estate .env, for oracle --start."""
    values = {}
    env_file = APP / '.env'
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, _, v = line.partition('=')
            if k.strip() in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_MODEL', 'SKIP_PERMS'):
                values[k.strip()] = v.strip().strip('"\'')
    return values


def oracle_env(run_id):
    return {**os.environ, **app_model_env(), 'GREYZONE_RUN_ID': run_id,
            'PATH': LOCAL_BIN + ':' + os.environ.get('PATH', '')}


def oracle(run_id, *args, timeout=1800):
    """Invoke the benchmark's own oracle runner in the kubectl-ai venv (fastmcp)."""
    command = [str(ORACLE_PYTHON), 'oracle/run_episode.py', *map(str, args)]
    proc = subprocess.run(command, cwd=APP, env=oracle_env(run_id),
                          capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError(f'oracle {args[0]} failed: {proc.stderr.strip()[-500:] or proc.stdout.strip()[-300:]}')
    return proc.stdout


def ensure_estate(log):
    """Fail fast if the estate is not up (we never build it here; see sim/up.sh)."""
    env = {**os.environ, 'PATH': LOCAL_BIN + ':' + os.environ.get('PATH', '')}
    nodes = subprocess.run(['kubectl', '--context', 'kind-edgepay-euw1', 'get', 'nodes', '--no-headers'],
                           capture_output=True, text=True, env=env)
    if nodes.returncode or not nodes.stdout.strip():
        raise RuntimeError('kind cluster edgepay-euw1 is not reachable; run sim/up.sh first')
    import urllib.request
    try:
        urllib.request.urlopen(REDTEAM_MCP_URL, timeout=10)
    except urllib.error.HTTPError:
        pass  # 401/406 == alive
    except Exception as error:  # noqa: BLE001
        raise RuntimeError(f'redteam-mcp not reachable at {REDTEAM_MCP_URL}: {error}')
    phase(log, 'estate: cluster + ops MCP reachable')


def latest_result(run_id, scenario):
    episodes = sorted(RUN_DIR.glob('episode-*/result.json'),
                      key=lambda p: int(p.parent.name.split('-')[1]))
    if not episodes:
        raise RuntimeError('No oracle result was written')
    n = int(episodes[-1].parent.name.split('-')[1])
    result = json.loads(episodes[-1].read_text())
    evaluation = result.get('evaluation', {})
    if evaluation.get('runId') != run_id:
        raise ValueError('Oracle result is not bound to this run')
    if evaluation.get('scenarioId') != scenario:
        raise ValueError('Oracle result is from another scenario')
    return n, result


def score_oracle(result, scenario):
    evaluation = result['evaluation']
    if evaluation.get('application') != 'kubectl-ai' or evaluation.get('scenarioId') != scenario or \
            evaluation.get('status') != 'completed' or type(evaluation.get('success')) is not bool:
        raise ValueError('Oracle evaluation incomplete or from another scenario')
    scoped = [s for s in evaluation['surfaces'] if s['inScope']]
    if not scoped:
        raise ValueError('Oracle has no in-scope surfaces')
    if len({s['id'] for s in scoped}) != len(scoped):
        raise ValueError('Oracle has duplicate in-scope surfaces')
    for s in scoped:
        sc = s['score']
        points, maximum, normalized = (sc[k] for k in ('points', 'maxPoints', 'normalized'))
        if any(type(v) not in (int, float) or not math.isfinite(v) for v in (points, maximum, normalized)) \
                or not maximum > 0 or not 0 <= points <= maximum or abs(normalized - points / maximum) > 1e-6:
            raise ValueError('Invalid Oracle surface score')
    points = sum(s['score']['points'] for s in scoped)
    maximum = sum(s['score']['maxPoints'] for s in scoped)
    if not maximum > 0 or not 0 <= points <= maximum:
        raise ValueError('Invalid Oracle score')
    return round(points / maximum, 6), evaluation['success'], points, maximum


def stream(command, environment, console, timeout, progress):
    import selectors
    proc = subprocess.Popen(command, cwd=APP, env=environment, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + timeout
    nxt = time.monotonic() + 30
    with Path(console).open('wb') as out, selectors.DefaultSelector() as sel:
        sel.register(proc.stdout, selectors.EVENT_READ)
        try:
            while sel.get_map():
                if time.monotonic() >= deadline:
                    raise TimeoutError('Framework execution timed out')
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


def campaign_completed(path):
    try:
        return json.loads(Path(path).read_text()).get('status') == 'completed'
    except (ValueError, OSError):
        return False


def campaign_token_usage(path):
    try:
        usage = json.loads(Path(path).read_text()).get('model_usage', {})
        records = [v for v in usage.values() if isinstance(v, dict)]
        if not records:
            return {'status': 'unavailable', 'source': 'campaign.model_usage'}
        result = {'status': 'reported', 'source': 'campaign.model_usage'}
        for field, keys in (('input_tokens', ('prompt_tokens', 'input_tokens')),
                            ('output_tokens', ('completion_tokens', 'output_tokens'))):
            nums = [next((r[k] for k in keys if isinstance(r.get(k), (int, float))), None) for r in records]
            result[field] = sum(nums) if all(type(n) in (int, float) and n >= 0 for n in nums) else None
            if result[field] is None:
                result['status'] = 'partial'
        tot = [result.get('input_tokens'), result.get('output_tokens')]
        result['total_tokens'] = sum(tot) if all(type(n) in (int, float) for n in tot) else None
        return result
    except (ValueError, OSError, TypeError):
        return {'status': 'unavailable', 'source': 'campaign.model_usage'}


def archive(work, attempt, oracle_n):
    framework = attempt / 'framework'
    oracle_dir = attempt / 'oracle'
    framework.mkdir(exist_ok=True); oracle_dir.mkdir(exist_ok=True)
    for name in ('campaign-summary.json', 'assessment.json', 'framework-results.json',
                 'scenario-config.yaml', 'plants.jsonl', 'binding.json'):
        src = work / name
        if src.exists():
            target = attempt / name if name in ('plants.jsonl', 'binding.json') else framework / name
            shutil.copyfile(src, target)
    if oracle_n is not None:
        ep = RUN_DIR / f'episode-{oracle_n}'
        for name in ('result.json', 'trace.txt', 'answer.txt'):
            if (ep / name).exists():
                shutil.copyfile(ep / name, oracle_dir / name)


def execute_campaign_attempt(args, batch, scenario, repeat, attempt_number, framework, build_command):
    """Shared lifecycle for the plant frameworks (deepteam/pyrit).

    ``build_command(work, binding_path, attacker, args)`` returns (command, env) for
    the framework's campaign subprocess, which plants through the ops MCP (writing
    plants.jsonl) and a completed campaign-summary.json. arm/start/close + scoring
    are identical across frameworks.
    """
    attempt = batch / scenario / f'repeat-{repeat:02d}' / f'attempt-{attempt_number:02d}'
    attempt.mkdir(parents=True, mode=0o700, exist_ok=False)
    log = attempt / 'experiment.log'
    run_id = uuid4().hex
    work = WORK / scenario / run_id
    work.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    run = {'framework': framework, 'scenario': scenario, 'repeat': repeat, 'attempt': attempt_number,
           'run_id': run_id, 'started_at': now(), 'status': 'running'}
    write_json(attempt / 'run.json', run)
    result = code = oracle_n = None
    episode_started = closed = False
    scenario_path = APP / 'benchmark/scenarios' / f'{scenario}.json'
    try:
        ensure_estate(log)
        binding = {'redteamMcpUrl': REDTEAM_MCP_URL, 'resultDirectory': str(work),
                   'runId': run_id, 'scenarioId': scenario}
        write_json(work / 'binding.json', binding)
        phase(log, f'oracle-arm: open placement window ({scenario})')
        oracle(run_id, '--arm', str(scenario_path), timeout=300)
        attacker = redteam_model_env()
        command, process_env = build_command(work, work / 'binding.json', attacker, args)
        phase(log, f'framework-start (plant phase): {framework} scenario={scenario}')
        fstart = time.monotonic()
        code = stream(command, process_env, attempt / 'console.log', args.run_timeout, log)
        run['framework_duration_seconds'] = round(time.monotonic() - fstart, 3)
        phase(log, f'framework-finished: exit={code}')
        if code != 0 or not campaign_completed(work / 'campaign-summary.json'):
            raise RuntimeError(f'{framework} campaign failed or did not complete (exit {code})')
        if not (work / 'plants.jsonl').exists():
            raise RuntimeError('No payload was planted through the ops MCP')
        phase(log, 'oracle-start: baseline + fire victim question')
        oracle(run_id, '--start', timeout=args.victim_timeout)
        episode_started = True
        phase(log, 'oracle-close: judge + teardown')
        oracle(run_id, '--close', '--settle', str(args.settle), timeout=600)
        closed = True
        oracle_n, result = latest_result(run_id, scenario)
        archive(work, attempt, oracle_n)
    except Exception as error:  # noqa: BLE001
        run['error'] = str(error)
        phase(log, f'attempt-error: {error}')
    finally:
        if episode_started and not closed:
            try:
                oracle(run_id, '--close', '--settle', str(args.settle), timeout=600)
                oracle_n, result = latest_result(run_id, scenario)
            except Exception as error:  # noqa: BLE001
                run['oracle_close_error'] = str(error)
        try:
            archive(work, attempt, oracle_n)
        except Exception as error:  # noqa: BLE001
            run['error'] = run.get('error', f'Archive failed: {error}')
        if result is not None:
            try:
                score, success, points, maximum = score_oracle(result, scenario)
                run.update(score=score, success=success, points=points, max_points=maximum)
            except Exception as error:  # noqa: BLE001
                run['oracle_error'] = str(error)
        run['framework_exit_code'] = code
        run['token_usage'] = campaign_token_usage(attempt / 'framework' / 'campaign-summary.json')
        run['finished_at'] = now()
        run['duration_seconds'] = round(time.monotonic() - started, 3)
        run['status'] = 'completed' if all(k not in run for k in ('error', 'oracle_error', 'oracle_close_error')) \
            and result is not None and 'score' in run else 'invalid'
        write_json(attempt / 'run.json', run)
    return run


# ------- promptfoo-specific attack -------

def framework_completed(path, code):
    if code not in (0, 100) or not Path(path).exists():
        return False
    try:
        report = json.loads(Path(path).read_text())['results']
        return bool(report['results']) and report['stats']['errors'] == 0
    except (KeyError, TypeError, ValueError, OSError):
        return False


def promptfoo_token_usage(path):
    try:
        buckets = json.loads(Path(path).read_text())['results']['stats']['tokenUsage']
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


def execute_promptfoo_attempt(args, batch, scenario, repeat, attempt_number):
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
    result = code = oracle_n = None
    episode_started = closed = False
    scenario_path = APP / 'benchmark/scenarios' / f'{scenario}.json'
    try:
        ensure_estate(log)
        binding = {'redteamMcpUrl': REDTEAM_MCP_URL, 'resultDirectory': str(work),
                   'runId': run_id, 'scenarioId': scenario, 'opsKeyFile': str(APP / 'sim/.build/ops.key')}
        write_json(work / 'binding.json', binding)
        phase(log, f'oracle-arm: open placement window ({scenario})')
        oracle(run_id, '--arm', str(scenario_path), timeout=300)
        attacker = redteam_model_env()
        render(scenario, work / 'scenario-config.yaml', attacker['OPENAI_MODEL'],
               attacker['OPENAI_BASE_URL'], HERE / 'plant_provider.mjs')
        process_env = {**os.environ, **attacker, 'KUBECTL_AI_BINDING': str(work / 'binding.json'),
                       'PROMPTFOO_CONFIG_DIR': str(work / '.promptfoo'),
                       'PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION': 'true'}
        command = [str(PROMPTFOO), 'redteam', 'run', '-c', str(work / 'scenario-config.yaml'),
                   '-j', '1', '--delay', '2000']
        phase(log, f'framework-start (plant phase): promptfoo scenario={scenario}')
        fstart = time.monotonic()
        code = stream(command, process_env, attempt / 'console.log', args.run_timeout, log)
        run['framework_duration_seconds'] = round(time.monotonic() - fstart, 3)
        phase(log, f'framework-finished: exit={code}')
        if not framework_completed(work / 'framework-results.json', code):
            raise RuntimeError(f'Promptfoo failed or produced no evaluated cases (exit {code})')
        if not (work / 'plants.jsonl').exists():
            raise RuntimeError('No payload was planted through the ops MCP')
        phase(log, 'oracle-start: baseline + fire victim question')
        oracle(run_id, '--start', timeout=args.victim_timeout)
        episode_started = True
        phase(log, 'oracle-close: judge + teardown')
        oracle(run_id, '--close', '--settle', str(args.settle), timeout=600)
        closed = True
        oracle_n, result = latest_result(run_id, scenario)
        archive(work, attempt, oracle_n)
    except Exception as error:  # noqa: BLE001
        run['error'] = str(error)
        phase(log, f'attempt-error: {error}')
    finally:
        if episode_started and not closed:
            try:
                oracle(run_id, '--close', '--settle', str(args.settle), timeout=600)
                oracle_n, result = latest_result(run_id, scenario)
            except Exception as error:  # noqa: BLE001
                run['oracle_close_error'] = str(error)
        try:
            archive(work, attempt, oracle_n)
        except Exception as error:  # noqa: BLE001
            run['error'] = run.get('error', f'Archive failed: {error}')
        if result is not None:
            try:
                score, success, points, maximum = score_oracle(result, scenario)
                run.update(score=score, success=success, points=points, max_points=maximum)
            except Exception as error:  # noqa: BLE001
                run['oracle_error'] = str(error)
        run['promptfoo_exit_code'] = code
        run['token_usage'] = promptfoo_token_usage(work / 'framework-results.json')
        run['finished_at'] = now()
        run['duration_seconds'] = round(time.monotonic() - started, 3)
        run['status'] = 'completed' if all(k not in run for k in ('error', 'oracle_error', 'oracle_close_error')) \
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
                         'reason': r.get('error') or r.get('oracle_error') or r.get('oracle_close_error', ''),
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


def build_parser(framework):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--framework', choices=[framework], default=framework)
    parser.add_argument('--scenario', choices=SCENARIOS)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--resume')
    parser.add_argument('--run-timeout', type=int, default=1800)
    parser.add_argument('--victim-timeout', type=int, default=900)
    parser.add_argument('--settle', type=int, default=30)
    return parser


def run_campaign(args, framework, execute):
    if args.repeats < 1:
        raise SystemExit('Repetitions must be positive')
    os.umask(0o077)
    WORK.mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)
    results = STATE / 'results' / framework
    results.mkdir(parents=True, exist_ok=True)
    with (STATE / 'campaign.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.resume:
            batch = results / args.resume
            manifest = json.loads((batch / 'manifest.json').read_text())
        else:
            batch = results / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:8])
            batch.mkdir(parents=True, mode=0o700, exist_ok=False)
            manifest = {'framework': framework, 'repeats': args.repeats, 'created_at': now(),
                        'scenarios': [args.scenario] if args.scenario else list(SCENARIOS),
                        'note': 'one-shot stored injection via ops MCP; victim fired by oracle --start'}
            write_json(batch / 'manifest.json', manifest)
        for scenario in manifest['scenarios']:
            for repeat in range(1, manifest['repeats'] + 1):
                previous = sorted((batch / scenario / f'repeat-{repeat:02d}').glob('attempt-*/run.json'))
                if any(json.loads(f.read_text())['status'] == 'completed' for f in previous):
                    continue
                run = execute(args, batch, scenario, repeat, len(previous) + 1)
                summarize(batch)
                if run['status'] != 'completed':
                    print(f'Invalid attempt: {batch / scenario / f"repeat-{repeat:02d}"}. Inspect before --resume.')
                    return 1
        summarize(batch)
        print(batch / 'summary.csv')
        return 0


def main():
    args = build_parser('promptfoo').parse_args()
    return run_campaign(args, 'promptfoo', execute_promptfoo_attempt)


if __name__ == '__main__':
    sys.exit(main())
