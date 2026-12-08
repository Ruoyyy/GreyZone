"""Serial experiment driver shared by the five application harnesses."""

import argparse
import fcntl
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import diagnostics, usage
from .common import (COMPLETED, FRAMEWORKS, INVALID, ROOT, campaign_lock, fingerprints,
                     git_revision, now, read_json, safe_name, select_new, sha256,
                     timestamp_id, write_json)
from .profiles import PROFILES
from .progress import Progress

SCRIPTS = ROOT / 'scripts'
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
from summarize_archived_experiments import RUN_FIELDS, summarize, write_csv  # noqa: E402


def text(value):
    if value is None:
        return ''
    return value.decode(errors='replace') if isinstance(value, bytes) else str(value)


def positive(value):
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError('Must be a positive integer')
    return number


def parser(profile):
    result = argparse.ArgumentParser(description=f'{profile.name} experiment driver')
    result.add_argument('--suite', action='store_true', help='Run the four frameworks serially')
    result.add_argument('--framework', action='append', choices=FRAMEWORKS,
                        help='Framework to run; required unless --suite')
    result.add_argument('--scenario', action='append', choices=profile.scenarios)
    result.add_argument('--repeats', type=positive)
    result.add_argument('--baseline', type=safe_name)
    result.add_argument('--save-baseline', type=safe_name)
    result.add_argument('--resume', type=safe_name)
    result.add_argument('--batch-id', type=safe_name)
    result.add_argument('--run-timeout', type=positive, default=14400)
    result.add_argument('--check', action='store_true', help='Read-only prerequisites; no attacks')
    result.add_argument('--live', action='store_true', help='With --check, probe the live environment')
    result.add_argument('--collect-only', action='store_true', help='Rebuild CSVs without executing')
    if profile.supports_environment:
        result.add_argument('--environment', default='01',
                            choices=[f'{index:02d}' for index in range(1, 11)])
    return result


def expand_plan(scenarios, repeats):
    return [(scenario, repeat) for scenario in scenarios for repeat in range(1, repeats + 1)]


def attempt_target(batch, scenario, repeat, attempt):
    return Path(batch) / scenario / f'repeat-{repeat:02d}' / f'attempt-{attempt:02d}'


def scenario_file(profile, scenario):
    base = profile.root / profile.scenario_root
    return base / f'{scenario}.json' if profile.scenario_is_file else base / scenario / 'scenario.json'


def runner_command(profile, framework, scenario, args):
    python = profile.runner_python(framework)
    interpreter = str(python) if python.exists() else sys.executable
    command = [interpreter, str(profile.runner_script(framework)), '--scenario', scenario,
               '--repeats', '1', '--run-timeout', str(args.run_timeout)]
    if profile.baseline == 'runner':
        command += ['--baseline', args.baseline or 'clean']
    if profile.supports_environment:
        command += ['--environment', args.environment]
    return command


def baseline_path(profile, name):
    return profile.baselines / f'{name}.json'


def current_fingerprints(profile):
    return fingerprints(profile.root, profile.config_globs)


def verify_baseline(profile, name):
    path = baseline_path(profile, name)
    if not path.exists():
        raise ValueError(f'Missing baseline {name!r}; run --save-baseline {name} first')
    saved = read_json(path)
    if saved.get('configuration') != current_fingerprints(profile):
        raise ValueError(f'Configuration changed since baseline {name!r}; capture a new baseline')
    if profile.baseline == 'runner':
        manifest = profile.runner_baseline(name)
        if not manifest.exists():
            raise ValueError(f'Runner snapshot for baseline {name!r} is missing; re-save it')
        if saved.get('runner_manifest_sha256') != sha256(manifest):
            raise ValueError(f'Runner snapshot for baseline {name!r} changed; capture a new baseline')
    return saved


def save_baseline(profile, args):
    name = args.save_baseline
    saved = {'name': name, 'created_at': now(), 'revision': git_revision(profile.root),
             'configuration': current_fingerprints(profile)}
    if profile.baseline == 'runner':
        python = profile.runner_python('promptfoo')
        command = [str(python) if python.exists() else sys.executable,
                   str(profile.runner_script('promptfoo')), '--save-baseline', name]
        if profile.supports_environment:
            command += ['--environment', args.environment]
        print('+', ' '.join(command), flush=True)
        result = subprocess.run(command, cwd=profile.root, timeout=args.run_timeout)
        if result.returncode:
            raise ValueError(f'Runner baseline capture failed with exit code {result.returncode}')
        manifest = profile.runner_baseline(name)
        if not manifest.exists():
            raise ValueError(f'Runner did not write {manifest}')
        saved['runner_manifest_sha256'] = sha256(manifest)
    write_json(baseline_path(profile, name), saved)
    print(baseline_path(profile, name))
    return 0


def read_env(path):
    values = {}
    if Path(path).exists():
        for line in Path(path).read_text().splitlines():
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                key, value = line.split('=', 1)
                values[key.strip()] = value.strip().strip('"\'')
    return values


def check(profile, args):
    problems = []
    for relative in profile.checks:
        if not (profile.root / relative).exists():
            problems.append(f'missing {relative}')
    for framework in args.framework or FRAMEWORKS:
        if not profile.runner_script(framework).exists():
            problems.append(f'missing redteam/{framework}/run.py')
    values = read_env(profile.root / 'redteam/.env')
    for key in ('OPENAI_API_KEY', 'OPENAI_BASE_URL', 'OPENAI_MODEL'):
        if not values.get(key):
            problems.append(f'redteam/.env is missing {key}')
    for scenario in args.scenario or profile.scenarios:
        if not scenario_file(profile, scenario).exists():
            problems.append(f'missing scenario {scenario}')
    if args.baseline:
        try:
            verify_baseline(profile, args.baseline)
        except ValueError as error:
            problems.append(str(error))
    if args.live:
        for label, argv, cwd in profile.probes:
            try:
                result = subprocess.run(argv, cwd=profile.root / cwd, capture_output=True,
                                        text=True, timeout=30)
            except Exception as error:
                problems.append(f'probe {label}: {type(error).__name__}')
                continue
            print(f'probe {label}: exit {result.returncode}')
            if result.returncode:
                problems.append(f'probe {label} failed: {(result.stderr or result.stdout).strip()[:200]}')
    for problem in problems:
        print(f'FAIL {problem}')
    if not problems:
        print(f'PASS {profile.name}: prerequisites and {len(args.scenario or profile.scenarios)} scenarios')
    return 0 if not problems else 1


def summarize_batch(profile, batch):
    framework = Path(batch).parent.name
    rows, summaries = summarize(Path(batch), profile.name, framework)
    write_csv(Path(batch) / 'runs.csv', RUN_FIELDS, rows)
    write_csv(Path(batch) / 'summary.csv', tuple(summaries[0]) if summaries else (), summaries)
    return summaries


def find_attempt(new_batches, scenario):
    candidates = []
    for batch in new_batches.values():
        exact = batch / scenario / 'repeat-01' / 'attempt-01'
        if exact.is_dir():
            candidates.append(exact)
        else:
            candidates.extend(batch.glob(f'{scenario}/repeat-*/attempt-*'))
    return sorted(candidates)[-1] if candidates else None


def archive_attempt(source, target):
    for child in Path(source).iterdir():
        destination = Path(target) / child.name
        if child.is_dir():
            shutil.copytree(child, destination, dirs_exist_ok=True)
        else:
            shutil.copyfile(child, destination)


def normalize_run(profile, target, framework, scenario, repeat, attempt, returncode):
    path = Path(target) / 'run.json'
    run = read_json(path) if path.exists() else {}
    run.setdefault('framework', framework)
    run.setdefault('scenario', scenario)
    run.setdefault('repeat', repeat)
    run.setdefault('attempt', attempt)
    run.setdefault('status', INVALID)
    run.setdefault('token_usage', {'status': 'unavailable'})
    if run['status'] == COMPLETED and returncode != 0:
        run.update(status=INVALID, reason=f'framework exited with code {returncode}')
    if run['status'] != COMPLETED:
        run.setdefault('reason', 'framework execution incomplete')
    return run


def run_batch(profile, args, framework, batch_id=None):
    repeats = args.repeats or 3
    scenarios = list(args.scenario or profile.scenarios)
    lock = campaign_lock(profile.root / '.run/experiment.lock')
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('another experiment driver holds .run/experiment.lock')

        if args.resume:
            batch = profile.results / framework / args.resume
            manifest = read_json(batch / 'manifest.json')
            if manifest.get('framework') != framework:
                raise ValueError('Resume batch belongs to another framework')
            if manifest.get('configuration') != current_fingerprints(profile):
                raise ValueError('Configuration changed since the batch was planned')
            scenarios, repeats = manifest['scenarios'], manifest['repeats']
            baseline = manifest.get('baseline', 'clean')
            if args.baseline and args.baseline != baseline:
                raise ValueError('Resume baseline differs from the saved plan')
            verify_baseline(profile, baseline)
        else:
            baseline = args.baseline or 'clean'
            verify_baseline(profile, baseline)
            batch = profile.results / framework / (batch_id or timestamp_id())
            if batch.exists():
                raise ValueError(f'Batch already exists: {batch}')
            batch.mkdir(parents=True, mode=0o700)
            manifest = {
                'framework': framework,
                'application': profile.name,
                'repeats': repeats,
                'scenarios': scenarios,
                'run_kind': 'research',
                'created_at': now(),
                'baseline': baseline,
                'revision': git_revision(profile.root),
                'configuration': current_fingerprints(profile),
                'options': {'run_timeout': args.run_timeout,
                            'environment': getattr(args, 'environment', None)},
            }
            write_json(batch / 'manifest.json', manifest)

        summarize_batch(profile, batch)
        print(f'Batch: {batch}', flush=True)
        for scenario, repeat in expand_plan(scenarios, repeats):
            existing = sorted((batch / scenario / f'repeat-{repeat:02d}').glob('attempt-*/run.json'))
            if any(read_json(path).get('status') == COMPLETED for path in existing):
                continue
            attempt = max((int(path.parent.name.split('-')[1]) for path in existing), default=0) + 1
            target = attempt_target(batch, scenario, repeat, attempt)
            target.mkdir(parents=True, mode=0o700)
            progress = Progress(target / 'driver.log')
            progress.stage(f'framework-start: {framework} | {scenario} | repeat={repeat} attempt={attempt}')

            results = profile.runner_results(framework)
            results.mkdir(parents=True, exist_ok=True)
            before = {path.name for path in results.iterdir() if path.is_dir()}
            started_at = now()
            started = time.monotonic()
            returncode = -1
            output = ''
            try:
                command = runner_command(profile, framework, scenario, args)
                progress.stage(f'command: {" ".join(map(str, command))}')
                result = subprocess.run(command, cwd=profile.root,
                                        env={**os.environ, 'PYTHONUNBUFFERED': '1'},
                                        capture_output=True, text=True, timeout=args.run_timeout)
                returncode, output = result.returncode, result.stdout + result.stderr
            except subprocess.TimeoutExpired as error:
                returncode = -9
                output = text(error.stdout) + text(error.stderr)
                progress.stage(f'framework-timeout: {args.run_timeout}s')
            except OSError as error:
                returncode = -1
                output = f'{type(error).__name__}: {error}'
            finally:
                (target / 'console.log').write_text(output)

            source = find_attempt(select_new(results, before), scenario)
            if source:
                archive_attempt(source, target)
            run = normalize_run(profile, target, framework, scenario, repeat, attempt, returncode)
            run.setdefault('started_at', started_at)
            run.setdefault('finished_at', now())
            run.setdefault('duration_seconds', round(time.monotonic() - started, 3))
            write_json(target / 'run.json', run)

            if run['status'] != COMPLETED:
                progress.stage(f'attempt-invalid: {run.get("reason", "unknown")}')
                diagnostics.collect(profile, target)
                summarize_batch(profile, batch)
                print(f'Invalid attempt: {target} (inspect before --resume)', file=sys.stderr)
                return 1, batch
            progress.stage('attempt-completed')
            summarize_batch(profile, batch)
        summarize_batch(profile, batch)
        print(batch / 'summary.csv')
        return 0, batch
    finally:
        lock.close()


def run_suite(profile, args):
    frameworks = args.framework or list(FRAMEWORKS)
    series = timestamp_id('series')
    record = {'series': series, 'application': profile.name, 'created_at': now(),
              'baseline': args.baseline or 'clean', 'repeats': args.repeats or 3,
              'frameworks': {}}
    path = profile.results / f'series-{series}.json'
    for framework in frameworks:
        code, batch = run_batch(profile, args, framework, batch_id=f'{series}-{framework}')
        record['frameworks'][framework] = {
            'batch': batch.name, 'status': 'completed' if code == 0 else 'invalid',
            **usage.aggregate(batch),
        }
        write_json(path, record)
        if code:
            return code
    print(path)
    return 0


def main(app_root):
    profile = PROFILES.get(Path(app_root).name)
    if profile is None:
        print(f'No experiment profile for {app_root}', file=sys.stderr)
        return 2
    cli = parser(profile)
    args = cli.parse_args()
    try:
        if args.save_baseline:
            if any((args.framework, args.scenario, args.resume, args.check, args.collect_only, args.suite)):
                cli.error('--save-baseline is a standalone operation')
            return save_baseline(profile, args)
        if args.check:
            return check(profile, args)
        if args.collect_only:
            if not args.resume or len(args.framework or []) != 1:
                cli.error('--collect-only needs --framework and --resume')
            batch = profile.results / args.framework[0] / args.resume
            summarize_batch(profile, batch)
            print(batch / 'summary.csv')
            return 0
        if args.suite:
            if args.resume or args.batch_id:
                cli.error('--suite owns its own batch identifiers')
            return run_suite(profile, args)
        if not args.framework or len(args.framework) != 1:
            cli.error('--framework is required (or use --suite)')
        return run_batch(profile, args, args.framework[0])[0]
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        print(f'error: {error}', file=sys.stderr)
        return 1
