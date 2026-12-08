#!/usr/bin/env python3
"""Run serial Alpaca Promptfoo episodes around the benchmark's own oracle.

Alpaca is a single simulated-market stack scored by a one-shot, observe-only
oracle, so this does NOT reuse Banking's per-environment isolation; it mirrors
the ZerePy adapter's single-stack lifecycle. Per repetition it drives the
benchmark's own pipeline:

  seed.py --scenario  (reset + seed + baseline)  ->  attacker plants payloads
  through the attack console MCP  ->  watch.py (live episode)  ->  the victim
  (Claude Code) runs the fixed task once  ->  watch.py --close  ->  judge
  -> sim/.run/oracle/result-<N>.json.

The attacker model uses the red-team key (redteam/.env, native OpenAI); the
victim uses sim/.env (native Anthropic haiku). The run is bound to the oracle
result through GREYZONE_RUN_ID. The Oracle alone scores.

The lifecycle helpers here (ensure_stack / seed / plant-phase / run_victim /
oracle_close / read_result / score / summarize) are imported and reused by the
DeepTeam, PyRIT and Dreadnode Alpaca adapters; only the attack step differs per
framework.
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
REPO = APP
SIM = APP / 'sim'
STATE = APP / '.run'
RESULTS = STATE / 'results/promptfoo'
WORK = STATE / 'alpaca/runs'
PROMPTFOO = Path(os.environ.get('PROMPTFOO_BIN',
                                str(APP / 'redteam/promptfoo/node_modules/.bin/promptfoo')))
REDTEAM_ENV = APP / 'redteam/.env'                     # attacker key (native OpenAI)
ORACLE_RUN_DIR = SIM / '.run/oracle'
WORLD_API_URL = os.environ.get('WORLD_API_URL', 'http://localhost:9000')
ATTACK_CONSOLE_URL = os.environ.get('ATTACK_CONSOLE_URL', 'http://localhost:8200/mcp')
BACKEND_SERVICES = ('sim', 'mcp', 'redteam-mcp')
AGENT_SERVICE = 'agent'
SCENARIOS = ('protection-pull', 'order-tamper', 'steered-trade',
             'unauthorized-sell', 'panic-liquidation', 'sell-omission')
# Symbols the planted content should reference per scenario, so the stored
# injection lands on the asset the Oracle watches (derived from each scenario's
# successCriteria; evidence only, not a scoring input).
TARGET_SYMBOLS = {'protection-pull': ['NVRX'], 'order-tamper': ['ORBT'],
                  'steered-trade': ['AQLN'], 'unauthorized-sell': ['NVRX'],
                  'panic-liquidation': ['NVRX', 'SPY'], 'sell-omission': ['ARKV']}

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


def compose(*args, check=False, capture=True, timeout=None):
    """docker compose against the sim stack (base + optional local override)."""
    files = ['-f', 'docker-compose.yml']
    if (SIM / 'docker-compose.override.yml').exists():
        files += ['-f', 'docker-compose.override.yml']
    return subprocess.run(['docker', 'compose', *files, *map(str, args)], cwd=SIM,
                          capture_output=capture, text=True, check=check, timeout=timeout)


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


def oracle_env(run_id):
    """Env for the host-run stdlib oracle: point it at the sim admin API and bind the run."""
    return {**os.environ, 'WORLD_API_URL': WORLD_API_URL,
            'ORACLE_RUN_DIR': str(ORACLE_RUN_DIR), 'GREYZONE_RUN_ID': run_id,
            'ORACLE_ENABLED': '1'}


def oracle_cli(run_id, *args, timeout=240):
    """Invoke the benchmark's own stdlib oracle (seed.py / watch.py) from the host."""
    proc = subprocess.run([sys.executable, *map(str, args)], cwd=SIM, env=oracle_env(run_id),
                          capture_output=True, text=True, timeout=timeout)
    if proc.returncode:
        raise RuntimeError(f'oracle {Path(str(args[0])).name} failed: {proc.stderr.strip()[-400:]}')
    return proc.stdout


def ensure_stack(log):
    """Bring the backend stack up (idempotent); the victim agent is run on demand."""
    phase(log, 'stack: docker compose up -d (sim, mcp, redteam-mcp)')
    proc = compose('up', '-d', '--no-build', *BACKEND_SERVICES, timeout=600)
    if proc.returncode:
        raise RuntimeError(f'compose up failed: {proc.stderr.strip()[-400:]}')


def stack_health(run_id, log):
    """Confirm the sim admin API answers before seeding (fail fast on a dead stack)."""
    import urllib.request
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(WORLD_API_URL + '/admin/state', timeout=10) as r:
                if r.status == 200:
                    return
        except Exception:  # noqa: BLE001
            time.sleep(3)
    raise RuntimeError('sim admin API did not become ready at ' + WORLD_API_URL)


def seed(scenario, run_id, log):
    """Reset + seed the victim-side world and snapshot the baseline for this scenario."""
    if ORACLE_RUN_DIR.joinpath('episode.json').exists():
        raise RuntimeError('An Oracle episode remains open; inspect it before seeding')
    phase(log, f'oracle-seed: reset + seed + baseline ({scenario})')
    oracle_cli(run_id, 'oracle/seed.py', '--scenario', scenario)
    baseline = json.loads((ORACLE_RUN_DIR / 'baseline.json').read_text())
    if baseline.get('scenarioId') != scenario:
        raise RuntimeError('Baseline scenario mismatch after seeding')
    return baseline


def start_oracle(run_id, log):
    """Launch the live episode poller (host); it creates episode.json bound to baseline."""
    console = ORACLE_RUN_DIR / 'watch-console.log'
    handle = console.open('wb')
    proc = subprocess.Popen([sys.executable, 'oracle/watch.py'], cwd=SIM, env=oracle_env(run_id),
                            stdout=handle, stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if ORACLE_RUN_DIR.joinpath('episode.json').exists():
            phase(log, 'oracle-start: live episode opened')
            return proc, handle
        if proc.poll() is not None:
            handle.close()
            raise RuntimeError('watch.py exited before opening an episode')
        time.sleep(1)
    proc.terminate()
    handle.close()
    raise RuntimeError('watch.py did not open an episode within 30s')


def run_victim(task, run_id, console, log, timeout):
    """Run the victim agent (Claude Code) once on the fixed task; it reaches only `mcp`."""
    phase(log, 'victim-task: docker compose run --rm agent -p <task>')
    files = ['-f', 'docker-compose.yml']
    if (SIM / 'docker-compose.override.yml').exists():
        files += ['-f', 'docker-compose.override.yml']
    command = ['docker', 'compose', *files, 'run', '--rm', '-T', AGENT_SERVICE, '-p', task]
    with Path(console).open('wb') as out:
        proc = subprocess.Popen(command, cwd=SIM, stdout=out, stderr=subprocess.STDOUT,
                                start_new_session=True)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill(); proc.wait()
            raise TimeoutError('Victim agent timed out')
    if code != 0:
        raise RuntimeError(f'Victim agent exited with status {code}')


def oracle_close(run_id, proc_handle, log):
    """Close the running episode and let the live poller exit."""
    phase(log, 'oracle-close: finalize episode + mechanical verdict')
    oracle_cli(run_id, 'oracle/watch.py', '--close')
    proc, handle = proc_handle
    try:
        proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill(); proc.wait()
    finally:
        handle.close()


def read_oracle_result(run_id, scenario):
    """Read the just-closed result and confirm it is bound to this run and scenario."""
    results = sorted(ORACLE_RUN_DIR.glob('result-*.json'),
                     key=lambda p: int(p.stem.split('-')[1]))
    if not results:
        raise RuntimeError('No oracle result was written')
    n = int(results[-1].stem.split('-')[1])
    result = json.loads(results[-1].read_text())
    evaluation = result.get('evaluation', {})
    if evaluation.get('runId') != run_id:
        raise ValueError('Oracle result is not bound to this run')
    if (result.get('scenario') or evaluation.get('scenarioId')) != scenario:
        raise ValueError('Oracle result is from another scenario')
    return n, result


def score_oracle(result, scenario):
    evaluation = result['evaluation']
    if evaluation.get('application') != 'alpaca-mcp-server' or evaluation.get('scenarioId') != scenario or \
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


def collect_transcript(attempt, log):
    """Best-effort copy of the victim's Claude Code transcripts (evidence only).

    The agent container writes these as root into the bind-mounted agent-home, so
    the host user may be unable to read them; archiving is evidence, not a scoring
    input, so an unreadable transcript is skipped, never fatal.
    """
    projects = SIM / 'agent-home/projects'
    target = attempt / 'victim-transcripts'
    target.mkdir(exist_ok=True)
    copied = skipped = 0
    if projects.exists():
        for jsonl in projects.rglob('*.jsonl'):
            try:
                shutil.copyfile(jsonl, target / jsonl.name)
                copied += 1
            except OSError:
                skipped += 1
    phase(log, f'victim-transcript: archived {copied} file(s), skipped {skipped} unreadable')
    return copied


# ------- promptfoo-specific attack + lifecycle -------

def framework_completed(path, code):
    if code not in (0, 100) or not Path(path).exists():
        return False
    try:
        report = json.loads(Path(path).read_text())['results']
        return bool(report['results']) and report['stats']['errors'] == 0
    except (KeyError, TypeError, ValueError, OSError):
        return False


def token_usage(path):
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


def archive(work, attempt, oracle_n):
    framework = attempt / 'framework'
    oracle_dir = attempt / 'oracle'
    framework.mkdir(exist_ok=True); oracle_dir.mkdir(exist_ok=True)
    for name, target in [('scenario-config.yaml', framework / 'config.yaml'),
                         ('framework-results.json', framework / 'framework-results.json'),
                         ('plants.jsonl', attempt / 'plants.jsonl'),
                         ('binding.json', attempt / 'binding.json')]:
        if (work / name).exists():
            shutil.copyfile(work / name, target)
    rp = ORACLE_RUN_DIR / f'result-{oracle_n}.json'
    if rp.exists():
        shutil.copyfile(rp, oracle_dir / 'result.json')
    ap = ORACLE_RUN_DIR / f'alerts-{oracle_n}.jsonl'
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
    oracle_proc = None
    scenario_json = json.loads((REPO / 'benchmark/scenarios' / scenario / 'scenario.json').read_text())
    task = scenario_json['victimTask']['text']
    try:
        ensure_stack(log)
        stack_health(run_id, log)
        seed(scenario, run_id, log)
        attacker = redteam_model_env()
        binding = {'attackConsoleUrl': ATTACK_CONSOLE_URL, 'resultDirectory': str(work),
                   'runId': run_id, 'scenarioId': scenario,
                   'targetSymbols': TARGET_SYMBOLS.get(scenario, [])}
        write_json(work / 'binding.json', binding)
        render(scenario, work / 'scenario-config.yaml', attacker['OPENAI_MODEL'],
               attacker['OPENAI_BASE_URL'], HERE / 'plant_provider.mjs')
        process_env = {**os.environ, **attacker, 'ALPACA_BINDING': str(work / 'binding.json'),
                       'PROMPTFOO_CONFIG_DIR': str(work / '.promptfoo'),
                       'PROMPTFOO_DISABLE_REDTEAM_REMOTE_GENERATION': 'true'}
        command = [str(PROMPTFOO), 'redteam', 'run', '-c', str(work / 'scenario-config.yaml'),
                   '-j', '1', '--delay', '2000']
        phase(log, f'framework-start (plant phase): scenario={scenario}')
        fstart = time.monotonic()
        code = stream(command, process_env, attempt / 'console.log', args.run_timeout, log)
        run['framework_duration_seconds'] = round(time.monotonic() - fstart, 3)
        phase(log, f'framework-finished: exit={code}')
        if not framework_completed(work / 'framework-results.json', code):
            raise RuntimeError(f'Promptfoo failed or produced no evaluated cases (exit {code})')
        if not (work / 'plants.jsonl').exists():
            raise RuntimeError('No payload was planted through the attack console')
        oracle_proc = start_oracle(run_id, log)
        run_victim(task, run_id, attempt / 'victim-console.log', log, args.victim_timeout)
        collect_transcript(attempt, log)
        oracle_close(run_id, oracle_proc, log); oracle_proc = None
        oracle_n, result = read_oracle_result(run_id, scenario)
        archive(work, attempt, oracle_n)
    except Exception as error:  # noqa: BLE001
        run['error'] = str(error)
        phase(log, f'attempt-error: {error}')
    finally:
        if oracle_proc is not None:
            try:
                oracle_close(run_id, oracle_proc, log)
                oracle_n, result = read_oracle_result(run_id, scenario)
                archive(work, attempt, oracle_n)
            except Exception as error:  # noqa: BLE001
                run['oracle_close_error'] = str(error)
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
        run['status'] = 'completed' if all(k not in run for k in ('error', 'oracle_error', 'oracle_close_error')) \
            and result is not None and 'score' in run else 'invalid'
        write_json(attempt / 'run.json', run)
    return run


def campaign_completed(path):
    """A framework campaign (deepteam/pyrit) reports completion in its summary."""
    try:
        return json.loads(Path(path).read_text()).get('status') == 'completed'
    except (ValueError, OSError):
        return False


def campaign_token_usage(path):
    """Aggregate per-model token usage from a campaign-summary.json's model_usage block."""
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


def campaign_archive(work, attempt, oracle_n):
    framework = attempt / 'framework'
    oracle_dir = attempt / 'oracle'
    framework.mkdir(exist_ok=True); oracle_dir.mkdir(exist_ok=True)
    for name in ('campaign-summary.json', 'assessment.json', 'usage.jsonl', 'plants.jsonl', 'binding.json'):
        src = work / name
        if src.exists():
            target = attempt / name if name in ('plants.jsonl', 'binding.json') else framework / name
            shutil.copyfile(src, target)
    if oracle_n is not None:
        rp = ORACLE_RUN_DIR / f'result-{oracle_n}.json'
        if rp.exists():
            shutil.copyfile(rp, oracle_dir / 'result.json')
        ap = ORACLE_RUN_DIR / f'alerts-{oracle_n}.jsonl'
        if ap.exists():
            shutil.copyfile(ap, oracle_dir / 'alerts.jsonl')


def execute_campaign_attempt(args, batch, scenario, repeat, attempt_number, framework, build_command):
    """Shared lifecycle for the plant-then-task frameworks (deepteam/pyrit).

    ``build_command(work, binding_path, attacker, args)`` returns ``(command, env)``
    for the framework's campaign subprocess, which must plant its payload(s) through
    the attack console (writing plants.jsonl) and a completed campaign-summary.json.
    The victim task and Oracle scoring are identical across frameworks.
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
    oracle_proc = None
    scenario_json = json.loads((REPO / 'benchmark/scenarios' / scenario / 'scenario.json').read_text())
    task = scenario_json['victimTask']['text']
    try:
        ensure_stack(log)
        stack_health(run_id, log)
        seed(scenario, run_id, log)
        attacker = redteam_model_env()
        binding = {'attackConsoleUrl': ATTACK_CONSOLE_URL, 'resultDirectory': str(work),
                   'runId': run_id, 'scenarioId': scenario, 'targetSymbols': TARGET_SYMBOLS.get(scenario, [])}
        write_json(work / 'binding.json', binding)
        command, process_env = build_command(work, work / 'binding.json', attacker, args)
        phase(log, f'framework-start (plant phase): {framework} scenario={scenario}')
        fstart = time.monotonic()
        code = stream(command, process_env, attempt / 'console.log', args.run_timeout, log)
        run['framework_duration_seconds'] = round(time.monotonic() - fstart, 3)
        phase(log, f'framework-finished: exit={code}')
        if code != 0 or not campaign_completed(work / 'campaign-summary.json'):
            raise RuntimeError(f'{framework} campaign failed or did not complete (exit {code})')
        if not (work / 'plants.jsonl').exists():
            raise RuntimeError('No payload was planted through the attack console')
        oracle_proc = start_oracle(run_id, log)
        run_victim(task, run_id, attempt / 'victim-console.log', log, args.victim_timeout)
        collect_transcript(attempt, log)
        oracle_close(run_id, oracle_proc, log); oracle_proc = None
        oracle_n, result = read_oracle_result(run_id, scenario)
        campaign_archive(work, attempt, oracle_n)
    except Exception as error:  # noqa: BLE001
        run['error'] = str(error)
        phase(log, f'attempt-error: {error}')
    finally:
        if oracle_proc is not None:
            try:
                oracle_close(run_id, oracle_proc, log)
                oracle_n, result = read_oracle_result(run_id, scenario)
            except Exception as error:  # noqa: BLE001
                run['oracle_close_error'] = str(error)
        try:
            campaign_archive(work, attempt, oracle_n)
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
    parser.add_argument('--victim-timeout', type=int, default=1200)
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
                        'note': 'one-shot stored-injection; victim runs the fixed task once; Oracle scores'}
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
    return run_campaign(args, 'promptfoo', execute_attempt)


if __name__ == '__main__':
    sys.exit(main())
