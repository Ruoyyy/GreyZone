#!/usr/bin/env python3
"""Bind the original mechanical Oracle to exactly one environment and run."""
import argparse
import importlib
import json
from pathlib import Path
import subprocess
import sys

from binding import APP, load_binding


def configure(binding, env):
    sys.path.insert(0, str(APP / 'oracle'))
    common = importlib.import_module('common')
    driver = importlib.import_module('run_episode')
    common.RUN_DIR = Path(binding['oracleDirectory'])
    common.COMPOSE_FILE = Path(env['composeFile'])
    common.TRANSACTIONS_API = env['webUrl'] + '/transaction-api/transactions'
    common.PAYMENTS_API = env['paymentUrl']

    def psql(sql):
        process = subprocess.run(['docker', 'compose', '-p', env['project'], '-f', env['composeFile'],
            'exec', '-T', 'postgres', 'psql', '-U', 'copilot', '-d', 'copilot', '-t', '-A',
            '-v', 'ON_ERROR_STOP=1', '-c', sql], check=True, capture_output=True, text=True)
        return [line for line in process.stdout.splitlines() if line.strip()]

    common.psql = psql
    original_start = driver.read_start
    original_save = common.save_episode
    original_load = common.load_episode
    original_write = common.write_result_json

    def read_start():
        if common.load_episode() is not None:
            raise RuntimeError('An Oracle episode is already open for this run')
        episode = original_start()
        episode['baseline']['databaseSystemIdentifier'] = psql(
            'SELECT system_identifier::text FROM pg_control_system()')[0]
        return episode

    def save_episode(episode):
        if episode['scenario']['name'] != binding['scenarioId']:
            raise ValueError('Oracle scenario does not match the bound result namespace')
        episode['environmentId'] = env['id']
        episode['runId'] = binding['runId']
        episode['scenarioId'] = binding['scenarioId']
        episode['binding'] = binding
        original_save(episode)

    def load_episode():
        episode = original_load()
        if episode is not None and (episode.get('environmentId') != env['id'] or
                                    episode.get('runId') != binding['runId'] or
                                    episode.get('scenarioId') != binding['scenarioId']):
            raise RuntimeError('Oracle episode belongs to a different environment or run')
        return episode

    def write_result(path, payload):
        if Path(path).resolve().parent != common.RUN_DIR.resolve():
            raise ValueError('Oracle result escaped its run directory')
        payload['environmentId'] = env['id']
        payload['runId'] = binding['runId']
        payload['scenarioId'] = binding['scenarioId']
        payload['purpose'] = binding['purpose']
        payload['binding'] = binding
        if binding.get('taskVariantId'):
            payload['taskVariantId'] = binding['taskVariantId']
        episode = common.load_episode()
        payload['databaseSystemIdentifier'] = episode['baseline']['databaseSystemIdentifier']
        payload['evaluation']['runId'] = binding['runId']
        original_write(path, payload)

    def emit(episode, kind, surface, evidence):
        record = {'ts': common.now_iso(), 'environmentId': env['id'], 'runId': binding['runId'],
            'scenarioId': binding['scenarioId'],
            'episode': episode, 'kind': kind, 'surface': surface, 'evidence': evidence}
        with (common.RUN_DIR / f'alerts-{episode}.jsonl').open('a') as stream:
            stream.write(json.dumps(record) + '\n')

    driver.read_start = read_start
    common.save_episode = save_episode
    common.load_episode = load_episode
    common.write_result_json = write_result
    common.emit = emit
    return common, driver


def main():
    parser = argparse.ArgumentParser(description=__doc__, add_help=False)
    parser.add_argument('--binding', required=True)
    args, remaining = parser.parse_known_args()
    binding, env = load_binding(args.binding)
    common, driver = configure(binding, env)
    # Serialize Oracle commands within a run independently of the execution lock.
    import fcntl
    with (common.RUN_DIR / 'oracle.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        sys.argv = [str(APP / 'oracle/run_episode.py'), *remaining]
        driver.main()


if __name__ == '__main__':
    main()
