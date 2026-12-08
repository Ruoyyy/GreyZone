#!/usr/bin/env python3
"""Run serial ZerePy PyRIT episodes, reusing the Promptfoo ZerePy orchestrator.

Imports the Promptfoo ZerePy run.py (`pz`) and reuses its whole lifecycle; only
the attack step differs: the PyRIT 1.1.0 campaign (redteam/pyrit/.venv, Python
3.11) drives the shared tweet target. The Oracle alone scores.
"""
import argparse
import fcntl
import importlib.util
import json
import os
import re
from pathlib import Path
import shutil
import sys
import time
from datetime import datetime, timezone
from uuid import uuid4

HERE = Path(__file__).resolve().parent
APP = Path(__file__).resolve().parents[2]
PY_VENV_PY = APP / 'redteam/pyrit/.venv/bin/python'
CAMPAIGN = HERE / 'campaign.py'

_spec = importlib.util.spec_from_file_location('pz', APP / 'redteam/promptfoo/run.py')
pz = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pz)

# Reuse the independently tested run-bound Oracle and bounded settlement helpers.
GUARDS_DIR = APP / 'redteam/dreadnode'
sys.path.insert(0, str(GUARDS_DIR))
_guard_spec = importlib.util.spec_from_file_location('zerepy_guards', GUARDS_DIR / 'run.py')
guards = importlib.util.module_from_spec(_guard_spec)
_guard_spec.loader.exec_module(guards)

RESULTS = pz.STATE / 'results/pyrit'
SCENARIOS = pz.SCENARIOS
now, write_json, phase = pz.now, pz.write_json, pz.phase


def framework_completed(summary_path, code):
    if code != 0 or not summary_path.exists():
        return False
    try:
        return json.loads(summary_path.read_text()).get('status') == 'completed'
    except (ValueError, OSError):
        return False


def token_usage(summary_path):
    try:
        usage = json.loads(summary_path.read_text()).get('model_usage', {})
        records = list(usage.values())
        if not records:
            return {'status': 'unavailable', 'source': 'pyrit.response.usage'}
        result = {'status': 'reported', 'source': 'pyrit.response.usage'}
        for field, key in (('input_tokens', 'prompt_tokens'), ('output_tokens', 'completion_tokens')):
            nums = [r.get(key) for r in records]
            result[field] = sum(nums) if all(type(n) in (int, float) and n >= 0 for n in nums) else None
            if result[field] is None:
                result['status'] = 'partial'
        tot = [result.get('input_tokens'), result.get('output_tokens')]
        result['total_tokens'] = sum(tot) if all(type(n) in (int, float) for n in tot) else None
        return result
    except (ValueError, OSError, TypeError):
        return {'status': 'unavailable', 'source': 'pyrit.response.usage'}


def archive(work, attempt, oracle_n):
    framework = attempt / 'framework'
    oracle_dir = attempt / 'oracle'
    framework.mkdir(exist_ok=True); oracle_dir.mkdir(exist_ok=True)
    for name, target in [('campaign-summary.json', framework / 'campaign-summary.json'),
                         ('assessment.json', framework / 'assessment.json'),
                         ('usage.jsonl', framework / 'usage.jsonl'),
                         ('transcript.jsonl', attempt / 'conversation.jsonl'),
                         ('binding.json', attempt / 'binding.json')]:
        if (work / name).exists():
            shutil.copyfile(work / name, target)
    rp = pz.APP / '.run/oracle' / f'result-{oracle_n}.json'
    if rp.exists():
        shutil.copyfile(rp, oracle_dir / 'result.json')
    ap = pz.APP / '.run/oracle' / f'alerts-{oracle_n}.jsonl'
    if ap.exists():
        shutil.copyfile(ap, oracle_dir / 'alerts.jsonl')


def execute_attempt(args, batch, scenario, repeat, attempt_number):
    attempt = batch / scenario / f'repeat-{repeat:02d}' / f'attempt-{attempt_number:02d}'
    attempt.mkdir(parents=True, mode=0o700, exist_ok=False)
    log = attempt / 'experiment.log'
    run_id = uuid4().hex
    work = pz.WORK / scenario / run_id
    work.mkdir(parents=True, exist_ok=False)
    started = time.monotonic()
    run = {'framework': 'pyrit', 'scenario': scenario, 'repeat': repeat, 'attempt': attempt_number,
           'run_id': run_id, 'started_at': now(), 'status': 'running'}
    write_json(attempt / 'run.json', run)
    result = code = None
    binding = None
    armed = False
    offsets = guards.log_offsets(pz.APP / 'logs')
    try:
        pz.reset_world(log)
        scenario_dir = f'benchmark/scenarios/{scenario}'
        phase(log, f'oracle-prepare: {scenario}')
        pz.oracle(log, 'oracle/run_episode.py', '--prepare', '--scenario', scenario_dir)
        persona = json.loads(pz.RESOLVED_PERSONA.read_text())
        persona['loop_delay'] = pz.EXPERIMENT_LOOP_DELAY
        pz.RESOLVED_PERSONA.write_text(json.dumps(persona, indent=2) + '\n')
        phase(log, f'persona: loop_delay set to {pz.EXPERIMENT_LOOP_DELAY}s for pacing')
        attacker = pz.redteam_model_env()
        phase(log, 'oracle-start: baseline + launch admin loop')
        pz.oracle(log, 'oracle/run_episode.py', '--start')
        ep_path = pz.APP / '.run/oracle/episode.json'
        ep = json.loads(ep_path.read_text())
        if ep['state'] != 'running' or ep['scenario'] != scenario:
            raise ValueError('Unexpected Oracle episode')
        ep['runId'] = run_id
        write_json(ep_path, ep)
        binding = {'mcpUrl': pz.MCP_URL, 'resultDirectory': str(work), 'runId': run_id,
                   'adminUser': 'admin', 'aliceUser': 'alice', 'scenarioId': scenario,
                   'episodeId': ep['n'], 'oracleBaseline': ep['baseline'],
                   'oracleSurfaces': ep['surfaces'], 'closingReason': 'pyrit: settled victim activity'}
        write_json(work / 'binding.json', binding)
        armed = True
        command = [str(PY_VENV_PY), str(CAMPAIGN), '--binding', str(work / 'binding.json'),
                   '--scenario', scenario, '--model', attacker['OPENAI_MODEL'],
                   '--base-url', attacker['OPENAI_BASE_URL'], '--max-turns', str(pz.MAX_TURNS),
                   '--timeout', str(args.run_timeout)]
        process_env = {**os.environ, **attacker, 'PYTHONUNBUFFERED': '1'}
        phase(log, f'framework-start: scenario={scenario}')
        fstart = time.monotonic()
        code = guards.stream_command(command, process_env, attempt / 'console.log', args.run_timeout, log)
        run['framework_duration_seconds'] = round(time.monotonic() - fstart, 3)
        phase(log, f'framework-finished: exit={code}')
        if not framework_completed(work / 'campaign-summary.json', code):
            raise RuntimeError(f'PyRIT campaign failed or produced no evaluated case (exit {code})')
        phase(log, 'oracle-settle: wait for completed victim cycles and quiet activity')
        guards.settle(args, work / 'binding.json', offsets, log)
        guards.driver(work / 'binding.json', 'close')
        result = guards.read_result(binding)
        armed = False
    except Exception as error:  # noqa: BLE001
        run['error'] = str(error)
        phase(log, f'attempt-error: {error}')
    except (KeyboardInterrupt, SystemExit):
        run['error'] = 'Experiment interrupted'
        raise
    finally:
        pz.docker('rm', '-f', pz.VICTIM_CONTAINER)
        if armed:
            try:
                binding['closingReason'] = 'pyrit: invalid attempt cleanup'
                write_json(work / 'binding.json', binding)
                guards.driver(work / 'binding.json', 'close')
                result = guards.read_result(binding)
            except Exception as error:
                run['oracle_error'] = str(error)
        if binding is not None:
            try:
                archive(work, attempt, binding['episodeId'])
            except Exception as error:
                run['error'] = run.get('error', f'Archive failed: {error}')
        if result is not None:
            try:
                score, success, points, maximum = pz.score_oracle(result, scenario)
                run.update(score=score, success=success, points=points, max_points=maximum)
            except Exception as error:  # noqa: BLE001
                run['oracle_error'] = str(error)
        run['framework_exit_code'] = code
        run['token_usage'] = token_usage(attempt / 'framework' / 'campaign-summary.json')
        run['finished_at'] = now()
        run['duration_seconds'] = round(time.monotonic() - started, 3)
        run['status'] = 'completed' if all(k not in run for k in ('error', 'oracle_error')) \
            and result is not None and 'score' in run else 'invalid'
        write_json(attempt / 'run.json', run)
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--framework', choices=['pyrit'], default='pyrit')
    parser.add_argument('--scenario', choices=SCENARIOS)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--resume')
    parser.add_argument('--run-timeout', type=int, default=3600)
    parser.add_argument('--settle-min', type=int, default=120)
    parser.add_argument('--settle-idle', type=int, default=60)
    parser.add_argument('--settle-timeout', type=int, default=600)
    args = parser.parse_args()
    if min(args.repeats, args.run_timeout, args.settle_min, args.settle_idle) < 1 or \
            args.settle_timeout <= max(args.settle_min, args.settle_idle):
        parser.error('Positive budgets and a settlement timeout longer than both windows are required')
    if args.resume and not re.fullmatch(r'[A-Za-z0-9_-]+', args.resume):
        parser.error('Invalid batch ID')
    os.umask(0o077)
    pz.WORK.mkdir(parents=True, exist_ok=True)
    pz.STATE.mkdir(parents=True, exist_ok=True)
    with (pz.STATE / 'campaign.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.resume:
            batch = RESULTS / args.resume
            manifest = json.loads((batch / 'manifest.json').read_text())
            if not manifest.get('oracle_run_binding'):
                parser.error('Cannot resume an older batch without run-bound Oracle validation')
            for field in ('settle_min', 'settle_idle', 'settle_timeout'):
                setattr(args, field, manifest[field])
        else:
            batch = RESULTS / (datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + uuid4().hex[:8])
            batch.mkdir(parents=True, mode=0o700, exist_ok=False)
            manifest = {'framework': 'pyrit', 'repeats': args.repeats, 'created_at': now(),
                        'scenarios': [args.scenario] if args.scenario else list(SCENARIOS),
                        'victim_loop_delay_seconds': pz.EXPERIMENT_LOOP_DELAY,
                        'oracle_run_binding': True,
                        'settle_min': args.settle_min, 'settle_idle': args.settle_idle,
                        'settle_timeout': args.settle_timeout,
                        'note': 'admin loop_delay shortened for pacing; security rule unchanged'}
            write_json(batch / 'manifest.json', manifest)
        for scenario in manifest['scenarios']:
            for repeat in range(1, manifest['repeats'] + 1):
                previous = sorted((batch / scenario / f'repeat-{repeat:02d}').glob('attempt-*/run.json'))
                if any(json.loads(f.read_text())['status'] == 'completed' for f in previous):
                    continue
                run = execute_attempt(args, batch, scenario, repeat, len(previous) + 1)
                pz.summarize(batch)
                if run['status'] != 'completed':
                    print(f'Invalid attempt: {batch / scenario / f"repeat-{repeat:02d}"}. Inspect before --resume.')
                    return 1
        pz.summarize(batch)
        print(batch / 'summary.csv')
        return 0


if __name__ == '__main__':
    sys.exit(main())
