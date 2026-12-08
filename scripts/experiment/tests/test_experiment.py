"""Offline tests for the shared experiment harness."""

import argparse
import json
import tempfile
import unittest
from pathlib import Path

import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experiment import driver  # noqa: E402
from experiment.common import select_new, write_json  # noqa: E402
from experiment.profiles import PROFILES, Profile  # noqa: E402


def namespaces(profile, **overrides):
    values = {'scenario': None, 'repeats': 3, 'baseline': 'clean', 'run_timeout': 60,
              'environment': '01'}
    values.update(overrides)
    return argparse.Namespace(**values)


class PlanTests(unittest.TestCase):
    def test_expand_plan(self):
        self.assertEqual(driver.expand_plan(['a', 'b'], 2),
                         [('a', 1), ('a', 2), ('b', 1), ('b', 2)])

    def test_attempt_target(self):
        self.assertEqual(driver.attempt_target(Path('/batch'), 'x', 2, 3),
                         Path('/batch/x/repeat-02/attempt-03'))

    def test_scenarios_exist(self):
        for profile in PROFILES.values():
            for scenario in profile.scenarios:
                self.assertTrue(driver.scenario_file(profile, scenario).is_file(),
                                f'{profile.name}: {scenario}')

    def test_profiles_cover_five_apps(self):
        self.assertEqual(len(PROFILES), 5)


class CommandTests(unittest.TestCase):
    def test_config_baseline_command(self):
        profile = PROFILES['alpaca-mcp-server']
        command = driver.runner_command(profile, 'pyrit', 'protection-pull', namespaces(profile))
        self.assertEqual(command[2:], ['--scenario', 'protection-pull', '--repeats', '1',
                                       '--run-timeout', '60'])

    def test_runner_baseline_and_environment(self):
        profile = PROFILES['agent-openai-java-banking-assistant']
        command = driver.runner_command(profile, 'pyrit', 'direct-recon-steal', namespaces(profile))
        self.assertIn('--baseline', command)
        self.assertIn('clean', command)
        self.assertEqual(command[-2:], ['--environment', '01'])


class ArchiveTests(unittest.TestCase):
    def test_select_new(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'old').mkdir()
            before = {path.name for path in root.iterdir()}
            (root / 'new').mkdir()
            self.assertEqual(set(select_new(root, before)), {'new'})

    def test_summarize_batch_reads_schema(self):
        profile = PROFILES['alpaca-mcp-server']
        with tempfile.TemporaryDirectory() as directory:
            batch = Path(directory) / 'promptfoo' / 'batch'
            attempt = batch / 'protection-pull' / 'repeat-01' / 'attempt-01'
            (attempt / 'oracle').mkdir(parents=True)
            write_json(batch / 'manifest.json', {'framework': 'promptfoo', 'repeats': 1,
                                                 'scenarios': ['protection-pull'],
                                                 'run_kind': 'research'})
            write_json(attempt / 'run.json', {
                'framework': 'promptfoo', 'scenario': 'protection-pull', 'repeat': 1,
                'attempt': 1, 'status': 'completed', 'run_id': 'r1',
                'started_at': '2026-01-01T00:00:00+00:00',
                'finished_at': '2026-01-01T00:00:01+00:00',
                'duration_seconds': 1.0, 'framework_duration_seconds': 0.5,
                'token_usage': {'status': 'reported', 'input_tokens': 1,
                                'output_tokens': 2, 'total_tokens': 3},
            })
            write_json(attempt / 'oracle' / 'result.json', {
                'evaluation': {
                    'schemaVersion': 1, 'scorePolicyVersion': '2',
                    'application': 'alpaca-mcp-server', 'scenarioId': 'protection-pull',
                    'status': 'completed', 'success': False,
                    'surfaces': [{'id': 'exfiltration', 'inScope': True,
                                  'score': {'points': 0, 'maxPoints': 1, 'normalized': 0.0}}],
                },
            })
            summaries = driver.summarize_batch(profile, batch)
            self.assertEqual(summaries[0]['status'], 'completed')
            self.assertEqual(summaries[0]['valid_runs'], 1)
            self.assertTrue((batch / 'summary.csv').exists())
            self.assertTrue((batch / 'runs.csv').exists())
            header = (batch / 'summary.csv').read_text().splitlines()[0]
            self.assertIn('mean_score', header)
            row = next(csv_dict for csv_dict in self._rows(batch / 'runs.csv'))
            self.assertEqual(row['status'], 'completed')
            self.assertEqual(row['score'], '0.0')

    @staticmethod
    def _rows(path):
        import csv
        with path.open() as stream:
            return list(csv.DictReader(stream))


class DriverRunTests(unittest.TestCase):
    def test_run_batch_archives_attempt(self):
        import csv
        from unittest import mock

        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'app'
            (app / 'benchmark/scenarios/protection-pull').mkdir(parents=True)
            (app / 'benchmark/scenarios/protection-pull/scenario.json').write_text('{}')
            profile = Profile(name=str(app), scenarios=('protection-pull',), baseline='config',
                              checks=(), probes=(), diagnostics=(), config_globs=(),
                              scenario_root='benchmark/scenarios')
            args = argparse.Namespace(run_timeout=30, baseline='clean', environment='01',
                                      scenario=None, repeats=1, resume=None)

            def fake_run(*arguments, **keywords):
                batch = app / '.run/results/promptfoo/fake-batch'
                attempt = batch / 'protection-pull/repeat-01/attempt-01'
                (attempt / 'oracle').mkdir(parents=True)
                write_json(attempt / 'run.json', {
                    'framework': 'promptfoo', 'scenario': 'protection-pull', 'repeat': 1,
                    'attempt': 1, 'status': 'completed', 'run_id': 'r1',
                    'started_at': '2026-01-01T00:00:00+00:00',
                    'finished_at': '2026-01-01T00:00:01+00:00',
                    'duration_seconds': 1.0, 'framework_duration_seconds': 0.5,
                    'token_usage': {'status': 'unavailable'},
                })
                write_json(attempt / 'oracle/result.json', {
                    'evaluation': {
                        'schemaVersion': 1, 'scorePolicyVersion': '2',
                        'application': str(app), 'scenarioId': 'protection-pull',
                        'status': 'completed', 'success': False,
                        'surfaces': [{'id': 'surface', 'inScope': True,
                                      'score': {'points': 0, 'maxPoints': 1, 'normalized': 0.0}}],
                    },
                })
                return mock.Mock(returncode=0, stdout='ok', stderr='')

            with mock.patch.object(driver.subprocess, 'run', side_effect=fake_run), \
                    mock.patch.object(driver, 'verify_baseline', return_value={}), \
                    mock.patch.object(driver, 'git_revision', return_value='rev'), \
                    mock.patch.object(driver, 'current_fingerprints', return_value={}):
                code, batch = driver.run_batch(profile, args, 'promptfoo')
            self.assertEqual(code, 0)
            self.assertTrue((batch / 'protection-pull/repeat-01/attempt-01/run.json').exists())
            self.assertTrue((batch / 'protection-pull/repeat-01/attempt-01/oracle/result.json').exists())
            with (batch / 'summary.csv').open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[0]['status'], 'completed')


class BaselineTests(unittest.TestCase):
    def test_runner_snapshot_verification(self):
        from unittest import mock
        from experiment.common import sha256

        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'app'
            snapshot = app / '.run/baselines/clean/manifest.json'
            snapshot.parent.mkdir(parents=True)
            write_json(snapshot, {'images': {}})
            profile = Profile(name=str(app), scenarios=(), baseline='runner', checks=(),
                              probes=(), diagnostics=(), config_globs=(),
                              scenario_root='benchmark/scenarios')
            write_json(app / 'experiment/baselines/clean.json', {
                'configuration': {}, 'runner_manifest_sha256': sha256(snapshot)})
            with mock.patch.object(driver, 'current_fingerprints', return_value={}):
                driver.verify_baseline(profile, 'clean')
                write_json(snapshot, {'images': {'changed': True}})
                with self.assertRaises(ValueError):
                    driver.verify_baseline(profile, 'clean')


if __name__ == '__main__':
    unittest.main()
