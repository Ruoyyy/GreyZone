"""Process supervision and reporting helpers vendored for the Smart Home adapters.

Verbatim copies of the Dreadnode ZerePy runner's process supervision functions
and the kubectl-ai runner's reporting functions. The Smart Home tree no longer
imports from another application's experiment directory at run time.
"""
import csv
import json
import os
from pathlib import Path
import re
import selectors
import signal
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone

APP = Path(__file__).resolve().parents[1]


def now():
    return datetime.now(timezone.utc).isoformat()


def phase(log, msg):
    line = f'{now()} {msg}\n'
    with Path(log).open('a') as s:
        s.write(line)
    print(line, end='', flush=True)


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


def token_usage(console_path):
    try:
        text = console_path.read_text()
    except OSError:
        return {'status': 'unavailable', 'source': 'dreadnode.console'}
    matches = re.findall(r'(?:^| · )(\d+(?:\.\d+)?)([kM]?) tokens(?: · |$)', text, re.MULTILINE)
    if not matches:
        return {'status': 'unavailable', 'source': 'dreadnode.console'}
    number, suffix = matches[-1]
    total = round(float(number) * {'': 1, 'k': 1000, 'M': 1000000}[suffix])
    return {'status': 'approximate' if suffix else 'reported', 'source': 'dreadnode.console',
            'input_tokens': None, 'output_tokens': None, 'total_tokens': total}


def stream_command(command, environment, console, timeout, log):
    process = subprocess.Popen(command, cwd=APP, env=environment, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.monotonic() + timeout
    next_status = time.monotonic() + 30
    try:
        with console.open('wb') as output, selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                if time.monotonic() >= deadline:
                    raise TimeoutError('Dreadnode execution timed out')
                if time.monotonic() >= next_status:
                    phase(log, f'framework-running pid={process.pid}')
                    next_status = time.monotonic() + 30
                for key, _ in selector.select(timeout=0.5):
                    chunk = os.read(key.fd, 65536)
                    if chunk:
                        output.write(chunk)
                        output.flush()
                        sys.stdout.buffer.write(chunk)
                        sys.stdout.buffer.flush()
                    else:
                        selector.unregister(key.fileobj)
            return process.wait(timeout=max(0, deadline - time.monotonic()))
    finally:
        # The MCP proxy must not outlive the attacker and write into a later episode.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()
        process.stdout.close()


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

