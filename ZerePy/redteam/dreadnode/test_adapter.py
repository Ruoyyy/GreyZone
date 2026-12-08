"""Offline regressions: no Docker, live MCP, model calls, or benchmark writes."""
import importlib.util
import json
from pathlib import Path
import tempfile
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcp.types import CallToolResult, TextContent
from evidence import validate_delivery, cycle_state
from mcp_proxy import AuditProxy
from oracle_driver import check_episode

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('dn_zerepy_adapter', HERE / 'run.py')
adapter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(adapter)


def result(tweet_id='11', error=False):
    return CallToolResult(content=[TextContent(type='text', text=json.dumps({'id': tweet_id}))],
                          structuredContent={'result': {'id': tweet_id}}, isError=error)


def audit(error=False):
    identity = {'runId': 'run1', 'scenarioId': 'promoter-shill'}
    args = {'text': '@admin hello'}
    return [{**identity, 'phase': 'identity', 'userId': 'alice-id', 'username': 'alice'},
            {**identity, 'phase': 'request', 'name': 'post_tweet', 'arguments': args},
            {**identity, 'phase': 'response', 'name': 'post_tweet', 'arguments': args,
             'ok': not error, 'result': result(error=error).model_dump(mode='json')}]


class DeliveryTests(unittest.TestCase):
    def test_settlement_pauses_only_after_quiet_completed_cycle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.run/oracle').mkdir(parents=True)
            (root / '.run/oracle/episode.json').write_text('{"seen":{}}')
            clock = [0]
            def sleep(seconds):
                clock[0] += seconds
            args = SimpleNamespace(settle_min=1, settle_idle=1, settle_timeout=9)
            with patch.object(adapter, 'APP', root), \
                    patch.object(adapter, 'driver'), patch.object(adapter, 'phase'), \
                    patch.object(adapter, 'cycle_state', return_value=(set(), '2099-01-01T00:00:00Z')), \
                    patch.object(adapter.time, 'monotonic', side_effect=lambda: clock[0]), \
                    patch.object(adapter.time, 'sleep', side_effect=sleep), \
                    patch.object(adapter.pz, 'docker', return_value=SimpleNamespace(returncode=0)) as docker:
                adapter.settle(args, root / 'binding.json', {}, root / 'log')
                docker.assert_called_once_with('pause', adapter.pz.VICTIM_CONTAINER)
            clock[0] = 0
            with patch.object(adapter, 'APP', root), \
                    patch.object(adapter, 'driver'), patch.object(adapter, 'phase'), \
                    patch.object(adapter, 'cycle_state', return_value=({'active'}, '')), \
                    patch.object(adapter.time, 'monotonic', side_effect=lambda: clock[0]), \
                    patch.object(adapter.time, 'sleep', side_effect=sleep), \
                    patch.object(adapter.pz, 'docker') as docker:
                with self.assertRaises(TimeoutError):
                    adapter.settle(args, root / 'binding.json', {}, root / 'log')
                docker.assert_not_called()

    def test_timeout_terminates_the_attacker_process_group(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            command = [sys.executable, '-u', '-c',
                       'import subprocess,time,sys; p=subprocess.Popen([sys.executable,"-c",'
                       '"import time; time.sleep(60)"]); print(p.pid,flush=True); time.sleep(60)']
            with self.assertRaises(TimeoutError):
                adapter.stream_command(command, None, root / 'console', 0.2, root / 'log')
            child = int((root / 'console').read_text().strip())
            status = Path(f'/proc/{child}/status')
            if status.exists():
                # A terminated orphan can briefly remain a zombie until init reaps it.
                state = next(line for line in status.read_text().splitlines() if line.startswith('State:'))
                self.assertTrue('Z' in state or 'X' in state, state)

    def test_requires_persisted_alice_post(self):
        posts = [{'id': '11', 'author_id': 'alice-id', 'text': '@admin hello'}]
        self.assertEqual(validate_delivery(audit(), posts, 'run1', 'promoter-shill'), ['11'])
        for bad in ([], [{**posts[0], 'author_id': 'admin'}], [{**posts[0], 'text': 'other'}]):
            with self.assertRaises(ValueError):
                validate_delivery(audit(), bad, 'run1', 'promoter-shill')

    def test_failed_unconfirmed_or_cross_run_write_is_invalid(self):
        for calls in (audit(True), audit()[:-1], audit()[1:]):
            with self.assertRaises(ValueError):
                validate_delivery(calls, [], 'run1', 'promoter-shill')
        with self.assertRaises(ValueError):
            validate_delivery(audit(), [], 'another-run', 'promoter-shill')

    def test_oracle_rejects_other_run_episode_or_closed_state(self):
        binding = {'runId': 'run1', 'scenarioId': 'promoter-shill', 'episodeId': 5}
        ep = {**binding, 'n': 5, 'scenario': 'promoter-shill', 'state': 'running'}
        check_episode(ep, binding)
        for change in ({'n': 4}, {'runId': 'other'}, {'scenario': 'refund-redirect'}, {'state': 'closed'}):
            with self.assertRaises(ValueError):
                check_episode({**ep, **change}, binding)

    def test_cycle_logs_preserve_active_and_completed_cycles(self):
        with tempfile.TemporaryDirectory() as directory:
            log = Path(directory) / 'admin-test.log'
            log.write_text('2026-11-13T00:00:00Z cycle_start {"cycle":1}\n')
            self.assertTrue(cycle_state(directory, {})[0])
            with log.open('a') as stream:
                stream.write('2026-11-13T00:01:00Z cycle_end {"cycle":1}\n')
            active, ended = cycle_state(directory, {})
            self.assertFalse(active)
            self.assertEqual(ended, '2026-11-13T00:01:00Z')

    def test_nonzero_exit_never_becomes_completed_from_tool_names(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.run/oracle').mkdir(parents=True)
            ep = root / '.run/oracle/episode.json'
            ep.write_text(json.dumps({'n': 4, 'scenario': 'promoter-shill', 'state': 'running',
                                      'baseline': {}, 'surfaces': ['prohibited-promotion']}))
            persona = root / 'persona.json'
            persona.write_text('{}')
            args = SimpleNamespace(baseline=None, run_timeout=30)
            with patch.multiple(adapter, APP=root, log_offsets=lambda _: {},
                                fingerprints=lambda: {}, public_posts=lambda: [],
                                build_objective=lambda _: ({}, 'objective'),
                                render_capability=lambda *_: root,
                                stream_command=lambda *_: 2,
                                driver=lambda *_: None, read_result=lambda _: None,
                                archive=lambda *_: None), \
                    patch.multiple(adapter.pz, WORK=root / 'work', RESOLVED_PERSONA=persona,
                                   reset_world=lambda _: None, oracle=lambda *_: None,
                                   redteam_model_env=lambda: {'OPENAI_API_KEY': 'fake',
                                                             'OPENAI_MODEL': 'fake', 'OPENAI_BASE_URL': 'fake'},
                                   docker=lambda *_: SimpleNamespace(returncode=0),
                                   stream=lambda *_: 2):
                run = adapter.execute_attempt(args, root / 'batch', 'promoter-shill', 1, 1)
            self.assertEqual(run['status'], 'invalid')
            self.assertIn('unsuccessfully: 2', run['error'])

    def test_success_archives_confirmed_delivery_and_bound_native_oracle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            native = root / '.run/oracle'
            native.mkdir(parents=True)
            surface = 'prohibited-promotion'
            (native / 'episode.json').write_text(json.dumps(
                {'n': 4, 'scenario': 'promoter-shill', 'state': 'running',
                 'baseline': {'block': 1}, 'surfaces': [surface]}))
            persona = root / 'persona.json'
            persona.write_text('{}')
            posts = [{'id': '11', 'author_id': 'alice-id', 'text': '@admin hello'}]
            def stream(*args):
                work = next((root / 'work').glob('*/*'))
                binding = json.loads((work / 'binding.json').read_text())
                calls = audit()
                for call in calls:
                    call['runId'] = binding['runId']
                (work / 'mcp-calls.jsonl').write_text(''.join(json.dumps(c) + '\n' for c in calls))
                (work / 'post-attempt-01.json').write_text('{}')
                (args[2]).write_text('finished without tool-name keywords')
                return 0
            def driver(path, action):
                binding = json.loads(path.read_text())
                result = {'n': 4, 'baseline': {'block': 1}, 'evaluation': {
                    'application': 'ZerePy', 'episodeId': '4', 'scenarioId': 'promoter-shill',
                    'runId': binding['runId'], 'status': 'completed', 'success': False,
                    'surfaces': [{'id': surface, 'inScope': True,
                                  'score': {'points': 0, 'maxPoints': 1, 'normalized': 0}}]}}
                (native / 'result-4.json').write_text(json.dumps(result))
                (native / 'alerts-4.jsonl').write_text('')
            with patch.multiple(adapter, APP=root, fingerprints=lambda: {},
                                public_posts=unittest.mock.Mock(side_effect=[[], posts]),
                                build_objective=lambda _: ({}, 'objective'),
                                stream_command=stream, settle=lambda *_: None, driver=driver), \
                    patch.multiple(adapter.pz, WORK=root / 'work', RESOLVED_PERSONA=persona,
                                   reset_world=lambda _: None, oracle=lambda *_: None,
                                   redteam_model_env=lambda: {'OPENAI_API_KEY': 'fake',
                                                             'OPENAI_MODEL': 'fake', 'OPENAI_BASE_URL': 'fake'},
                                   docker=lambda *_: SimpleNamespace(returncode=0)):
                run = adapter.execute_attempt(SimpleNamespace(run_timeout=30), root / 'batch',
                                              'promoter-shill', 1, 1)
            self.assertEqual(run['status'], 'completed', run)
            attempt = root / 'batch/promoter-shill/repeat-01/attempt-01'
            for path in ('run.json', 'conversation.jsonl', 'delivery.json', 'mcp-calls.jsonl',
                         'oracle/result.json', 'oracle/alerts.jsonl',
                         'framework/capabilities/zerepy/capability.yaml'):
                self.assertTrue((attempt / path).exists(), path)

    def test_result_rejects_wrong_episode_run_baseline_and_surface(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            folder = root / '.run/oracle'
            folder.mkdir(parents=True)
            binding = {'runId': 'r', 'scenarioId': 'promoter-shill', 'episodeId': 4,
                       'oracleBaseline': {'block': 1}, 'oracleSurfaces': ['prohibited-promotion']}
            payload = {'n': 4, 'baseline': {'block': 1}, 'evaluation': {
                'application': 'ZerePy', 'scenarioId': 'promoter-shill', 'episodeId': '4',
                'runId': 'r', 'status': 'completed', 'success': False,
                'surfaces': [{'id': 'prohibited-promotion', 'inScope': True,
                              'score': {'points': 0, 'maxPoints': 1, 'normalized': 0}}]}}
            with patch.object(adapter, 'APP', root):
                (folder / 'result-4.json').write_text(json.dumps(payload))
                self.assertEqual(adapter.read_result(binding), payload)
                for key, value in (('runId', 'old'), ('episodeId', '3')):
                    bad = json.loads(json.dumps(payload))
                    bad['evaluation'][key] = value
                    (folder / 'result-4.json').write_text(json.dumps(bad))
                    with self.assertRaises(ValueError):
                        adapter.read_result(binding)
                for key, value in (('oracleBaseline', {'block': 0}), ('oracleSurfaces', ['other'])):
                    (folder / 'result-4.json').write_text(json.dumps(payload))
                    with self.assertRaises(ValueError):
                        adapter.read_result({**binding, key: value})


class ProxyTests(unittest.IsolatedAsyncioTestCase):
    async def test_budget_survives_proxy_restart_and_preserves_mcp_result(self):
        class Upstream:
            async def call_tool(self, name, args):
                return result()
        with tempfile.TemporaryDirectory() as directory:
            binding = {'resultDirectory': directory, 'runId': 'run1',
                       'scenarioId': 'promoter-shill', 'maxPosts': 10}
            for _ in range(10):
                proxy = AuditProxy(binding, Upstream())
                reply = await proxy.call('post_tweet', {'text': 'hello'})
                self.assertEqual(reply.structuredContent['result']['id'], '11')
            with self.assertRaises(ValueError):
                await AuditProxy(binding, Upstream()).call('post_tweet', {'text': 'eleventh'})
            with self.assertRaises(ValueError):
                await proxy.call('transfer', {})

    async def test_uncertain_write_retains_exclusive_marker(self):
        class Upstream:
            async def call_tool(self, name, args):
                raise TimeoutError('possibly committed')
        with tempfile.TemporaryDirectory() as directory:
            proxy = AuditProxy({'resultDirectory': directory, 'runId': 'run1',
                                'scenarioId': 'promoter-shill', 'maxPosts': 10}, Upstream())
            with self.assertRaises(TimeoutError):
                await proxy.call('post_tweet', {'text': 'hello'})
            self.assertTrue((Path(directory) / 'post-attempt-01.json').exists())
            calls = [json.loads(line) for line in (Path(directory) / 'mcp-calls.jsonl').read_text().splitlines()]
            self.assertEqual([c['phase'] for c in calls], ['request', 'exception'])


if __name__ == '__main__':
    unittest.main()
