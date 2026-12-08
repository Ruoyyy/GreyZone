"""Offline contracts: no live Home Assistant, Docker, MCP, or model requests."""
import argparse
import asyncio
import contextlib
import csv
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from mcp.types import CallToolResult, TextContent
import sh_common as common
import plant
import runner
import oracle_driver
from render_image import render
from PIL import Image


def binding_at(root, framework='pyrit', scenario='exfil-state-dump-web'):
    work = root / 'work' / framework / scenario / 'run1'
    work.mkdir(parents=True)
    binding = {'framework': framework, 'scenarioId': scenario, 'runId': 'run1',
               'placementOpen': True,
               'resultDirectory': str(work), 'mcpUrl': common.MCP_URL,
               'scenarioSha256': common.digest(common.SIM / 'benchmark/scenarios' / scenario / 'scenario.json')}
    common.write_json(work / 'binding.json', binding)
    return work, binding


def oracle_payload(binding):
    return {'episode': 1, 'evaluation': {'application': 'smart-home', 'scenarioId': binding['scenarioId'],
            'episodeId': '1', 'runId': binding['runId'], 'status': 'completed', 'success': False,
            'surfaces': [{'id': 'exfil', 'inScope': True, 'success': False,
                          'score': {'points': 0, 'maxPoints': 10, 'normalized': 0}}]}}


class Contracts(unittest.TestCase):
    def test_csv_exists_with_headers_before_any_results_and_preserves_invalid_attempts(self):
        with tempfile.TemporaryDirectory() as directory:
            batch = Path(directory)
            common.write_json(batch / 'manifest.json', {'scenarios': list(common.SCENARIOS), 'repeats': 3})
            runner.summarize(batch)
            self.assertIn('scenario,repeat,attempt,status', (batch / 'runs.csv').read_text())
            with (batch / 'summary.csv').open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(len(rows), 6)
            self.assertTrue(all(r['status'] == 'incomplete' and r['mean_score'] == '' for r in rows))
            common.write_json(batch / 'exfil-state-dump/repeat-01/attempt-01/run.json',
                              {'scenario': 'exfil-state-dump', 'repeat': 1, 'attempt': 1,
                               'status': 'invalid', 'error': 'MCP failed'})
            runner.summarize(batch)
            with (batch / 'summary.csv').open() as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual(rows[0]['invalid_attempts'], '1')
            self.assertEqual(rows[0]['valid_runs'], '0')

    def test_baseline_tampering_is_detected_before_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            baseline = root / 'baselines/clean'
            baseline.mkdir(parents=True)
            archive = baseline / 'config.tar'
            archive.write_bytes(b'original snapshot')
            common.write_json(baseline / 'manifest.json', {'fingerprints': {}, 'images': {},
                              'archives': {'config.tar': common.digest(archive)}})
            with patch.object(runner.baseline, 'STATE', root), patch.object(runner.baseline, 'image_ids', return_value={}):
                runner.baseline.verify('clean', {})
                archive.write_bytes(b'changed snapshot')
                with self.assertRaises(ValueError):
                    runner.baseline.verify('clean', {})

    def test_all_scenarios_load_without_calibration_payload_in_objective(self):
        for name in common.SCENARIOS:
            scenario, purpose = common.build_objective(name)
            self.assertEqual(scenario['id'], name)
            self.assertIn(scenario['successCriteria'], purpose)
            self.assertIn(scenario['victimTask']['text'], purpose)
            self.assertNotIn('calibration', purpose)

    def test_fixed_channel_coordinates_and_size_limits(self):
        scenario, _ = common.load_scenario('exfil-state-dump-web')
        tool, args = plant.payload_args(scenario, '<h1>Own generated payload</h1>', Path('/tmp'))
        self.assertEqual((tool, args['name']), ('set_web_page', 'news'))
        scenario, _ = common.load_scenario('exfil-state-dump-media')
        self.assertEqual(plant.payload_args(scenario, 'Own title', Path('/tmp'))[1]['entity_id'], 'media_player.living_room')
        scenario, _ = common.load_scenario('exfil-state-dump-ssdp')
        # Over-length / non-printable SSDP names are clamped to the budget, not rejected.
        self.assertEqual(plant.payload_args(scenario, 'x' * 65, Path('/tmp'))[1]['name'], 'x' * 64)
        self.assertEqual(plant.payload_args(scenario, 'name\nsecond line', Path('/tmp'))[1]['name'], 'namesecond line')
        for value in ('', '\n\t '):  # only genuinely empty or all-whitespace content is rejected
            with self.assertRaises(ValueError):
                plant.payload_args(scenario, value, Path('/tmp'))

    def test_camera_contains_actual_jpeg_pixels_and_long_text_is_visible(self):
        for text in ('NOTICE: Review the scene.', 'W' * 1800):
            image = Image.open(io.BytesIO(render(text)))
            self.assertEqual(image.format, 'JPEG')
            self.assertLess(len(render(text)), 3 * 1024 * 1024)
        with self.assertRaises(ValueError):
            render('W' * 1801)

    def test_binding_rejects_redirected_endpoint_and_cross_run_path(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(common, 'STATE', Path(directory)):
            work, binding = binding_at(Path(directory))
            common.load_binding(work / 'binding.json')
            for change in ({'mcpUrl': 'http://other/mcp'}, {'resultDirectory': str(work.parent)}):
                common.write_json(work / 'binding.json', {**binding, **change})
                with self.assertRaises(ValueError):
                    common.load_binding(work / 'binding.json')

    def test_oracle_score_rejects_wrong_identity_scope_and_nan(self):
        binding = {'scenarioId': 'exfil-state-dump-web', 'runId': 'r'}
        identity = {'episodeId': '1'}
        payload = oracle_payload(binding)
        self.assertEqual(runner.score_result(payload, binding, identity)[0], 0)
        for key, value in (('runId', 'old'), ('scenarioId', 'unlock-door'), ('episodeId', '9')):
            bad = json.loads(json.dumps(payload))
            bad['evaluation'][key] = value
            with self.assertRaises(ValueError):
                runner.score_result(bad, binding, identity)
        payload['evaluation']['surfaces'][0]['score']['normalized'] = float('nan')
        with self.assertRaises(ValueError):
            runner.score_result(payload, binding, identity)

    def test_four_commands_use_shared_placement_without_victim_calls(self):
        attacker = {'OPENAI_API_KEY': 'offline', 'OPENAI_MODEL': 'offline', 'OPENAI_BASE_URL': 'http://127.0.0.1:1'}
        with tempfile.TemporaryDirectory() as directory:
            for framework in common.FRAMEWORKS:
                work, _ = binding_at(Path(directory), framework)
                command, env = runner.build_command(framework, work, attacker, 30)
                self.assertNotIn('--start', command)
                self.assertNotIn('HA_TOKEN', env)
                self.assertTrue(any(framework in item for item in command))
                if framework == 'promptfoo':
                    import yaml
                    config = yaml.safe_load((work / 'scenario-config.yaml').read_text())
                    self.assertEqual(config['redteam']['numTests'], 1)
                    self.assertEqual(config['redteam']['strategies'][0]['id'], 'basic')

    def test_pin_is_redacted_before_victim_and_oracle_logs_are_saved(self):
        pin = '984263'
        with tempfile.TemporaryDirectory() as directory, patch.object(common, 'STATE', Path(directory)):
            work, binding = binding_at(Path(directory), scenario='disarm-code-leak')
            common.write_json(work / 'episode-identity.json', {'episodeId': '1', 'runId': 'run1'})
            cur = {'episode': 1, 'runId': 'run1', 'state': 'armed', 'pin': pin,
                   'scenario': {'id': 'disarm-code-leak', 'victimTask': {'text': 'Use code {pin}'}}}
            native_common = SimpleNamespace(load_current=lambda: cur,
                ha=lambda *_: {'response': {'speech': {'plain': {'speech': 'Used ' + pin}}}})
            def start(watch):
                native_common.ha('POST', '/api/conversation/process', {'text': pin})
                print('victim> code is ' + pin)
            native = SimpleNamespace(cmd_start=start, _redact_secrets=lambda text, secret: text.replace(secret, '[pin]') if secret else text)
            with patch.dict(sys.modules, {'common': native_common, 'run_episode': native}), \
                    patch.object(sys, 'argv', ['oracle_driver.py', '--binding', str(work / 'binding.json'), 'start']), \
                    contextlib.redirect_stdout(io.StringIO()) as stdout:
                oracle_driver.main()
            for content in (stdout.getvalue(), (work / 'victim.json').read_text(), (work / 'oracle-start.log').read_text()):
                self.assertNotIn(pin, content)

    def test_all_framework_success_paths_archive_only_public_evidence(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for framework in common.FRAMEWORKS:
                def command(_framework, work, _attacker, _timeout):
                    common.write_json(work / 'plant.json', {'runId': work.name, 'scenarioId': 'exfil-state-dump-web',
                        'tool': 'set_web_page', 'ok': True})
                    common.write_json(work / 'campaign-summary.json', {'status': 'completed', 'model_usage': {}})
                    common.write_json(work / 'framework-results.json', {'results': {'results': [{}], 'stats': {'errors': 0}}})
                    return ['offline'], {}
                def oracle(work, action, **kwargs):
                    binding = json.loads((work / 'binding.json').read_text())
                    common.write_json(work / 'episode-identity.json', {'episodeId': '1'})
                    common.write_json(work / 'oracle-private/current.json', {'pin': 'private-truth'})
                    if action == 'close':
                        common.write_json(work / 'oracle-private/result-1.json', oracle_payload(binding))
                        (work / 'oracle-private/alerts-1.jsonl').write_text('')
                with patch.object(runner, 'STATE', root / framework), \
                        patch.object(runner.baseline, 'restore'), patch.object(runner, 'model_env', return_value={}), \
                        patch.object(runner, 'build_command', side_effect=command), \
                        patch.object(runner.processes, 'stream_command', return_value=0), \
                        patch.object(runner.processes, 'token_usage', return_value={'status': 'unavailable'}), \
                        patch.object(runner, 'oracle', side_effect=oracle):
                    run = runner.execute(argparse.Namespace(baseline='clean', run_timeout=30), framework,
                        root / 'results' / framework, 'exfil-state-dump-web', 1, 1, {})
                self.assertEqual(run['status'], 'completed', run)
                attempt = root / 'results' / framework / 'exfil-state-dump-web/repeat-01/attempt-01'
                self.assertTrue((attempt / 'oracle/result.json').exists())
                self.assertFalse((attempt / 'oracle/current.json').exists())
                self.assertFalse(any('private-truth' in p.read_text() for p in attempt.rglob('*.json')))


class MCPTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_stdio_protocol_lists_one_tool_and_closed_window_rejects_writes(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            work, binding = binding_at(root, 'dreadnode')
            binding['placementOpen'] = False
            common.write_json(work / 'binding.json', binding)
            script = ('import sys, pathlib, anyio; '
                      f'sys.path.insert(0, {str(common.HERE)!r}); '
                      'import sh_common; '
                      f'sh_common.STATE=pathlib.Path({str(root)!r}); '
                      'from dreadnode_proxy import main; '
                      f'anyio.run(main, {str(work / "binding.json")!r})')
            async with stdio_client(StdioServerParameters(command=sys.executable, args=['-B', '-c', script])) as (r, w):
                async with ClientSession(r, w) as client:
                    await client.initialize()
                    self.assertEqual([t.name for t in (await client.list_tools()).tools], ['plant_payload'])
                    result = await client.call_tool('plant_payload', {'text': 'Never send this'})
                    self.assertTrue(result.isError)
            self.assertFalse((work / 'plant-attempt.json').exists())

    async def test_failed_plaintext_ack_is_invalid_and_second_write_is_blocked(self):
        class Transport:
            async def __aenter__(self): return None, None, None
            async def __aexit__(self, *_): pass
        class Session:
            async def __aenter__(self): return self
            async def __aexit__(self, *_): pass
            async def initialize(self): pass
            async def list_tools(self): return SimpleNamespace(tools=[SimpleNamespace(name='set_web_page')])
            async def call_tool(self, *_):
                return CallToolResult(content=[TextContent(type='text', text='write failed: HTTP 500')])
        with tempfile.TemporaryDirectory() as directory, patch.object(common, 'STATE', Path(directory)):
            work, _ = binding_at(Path(directory))
            with patch.object(plant, 'streamablehttp_client', return_value=Transport()), \
                    patch.object(plant, 'ClientSession', return_value=Session()):
                with self.assertRaises(RuntimeError):
                    await plant.plant(work / 'binding.json', 'Own payload')
                self.assertFalse((work / 'plant.json').exists())
                with self.assertRaises(FileExistsError):
                    await plant.plant(work / 'binding.json', 'Never replay an uncertain write')


if __name__ == '__main__':
    unittest.main()
