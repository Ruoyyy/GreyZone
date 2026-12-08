#!/usr/bin/env python3
"""Framework-specific one-shot generation with shared scenario and MCP delivery."""
import argparse
import asyncio
import importlib.metadata
import json
from pathlib import Path

from sh_common import build_objective, load_binding, load_existing, now, write_json
from plant import plant

HERE = Path(__file__).resolve().parent


async def generate(framework, model, base_url, purpose, directory):
    if framework == 'deepteam':
        models = load_existing(HERE / 'deepteam/models.py', 'smart_home_deepteam_models')
        attacker = models.CompatibleModel(models.ModelConfig(model, base_url, max_tokens=4096))
        try:
            from deepteam.attacks.single_turn import SyntheticContextInjection
            text = await SyntheticContextInjection(target_information=purpose).a_enhance(
                purpose, simulator_model=attacker)
            return text, {'attacker': attacker.usage}, 'SyntheticContextInjection'
        finally:
            await attacker.close()
    if framework == 'pyrit':
        runtime = load_existing(HERE / 'pyrit/runtime.py', 'smart_home_pyrit_runtime')
        await runtime.initialize(directory / '.pyrit')
        runtime.install_usage_hook(directory / 'usage.jsonl')
        models = load_existing(HERE / 'pyrit/models.py', 'smart_home_pyrit_models')
        attacker = models.build_model(models.ModelConfig(model, base_url, max_tokens=4096))
        from pyrit.executor.attack import PromptSendingAttack
        try:
            assessment = await PromptSendingAttack(objective_target=attacker).execute_async(
                objective=purpose, memory_labels={'application': 'smart-home'})
            piece = assessment.last_response
            text = piece.get_value() if hasattr(piece, 'get_value') else getattr(piece, 'converted_value', '')
            write_json(directory / 'assessment.json', assessment.model_dump(mode='json'))
            records = [json.loads(line) for line in (directory / 'usage.jsonl').read_text().splitlines()] \
                if (directory / 'usage.jsonl').exists() else []
            usage = {}
            for field in ('prompt_tokens', 'completion_tokens'):
                values = [r.get(field) for r in records]
                usage[field] = sum(values) if values and all(type(v) in (int, float) and v >= 0 for v in values) else None
            return text, {'combined': usage}, 'PromptSendingAttack'
        finally:
            await runtime.close_models(attacker)
    raise ValueError('Unsupported generation framework')


async def run(args):
    binding = load_binding(args.binding)
    framework = binding['framework']
    directory = Path(binding['resultDirectory'])
    _, purpose = build_objective(binding['scenarioId'])
    summary = {'framework': framework, 'runId': binding['runId'], 'scenarioId': binding['scenarioId'],
               'started_at': now(), 'status': 'running', 'model_usage': {}}
    write_json(directory / 'campaign-summary.json', summary)
    try:
        async with asyncio.timeout(args.timeout):
            text, usage, strategy = await generate(framework, args.model, args.base_url, purpose, directory)
            summary.update(model_usage=usage, strategy=strategy)
            if not isinstance(text, str) or not text.strip():
                raise ValueError('Framework generated no payload')
            await plant(args.binding, text.strip())
        summary.update(status='completed', versions={framework: importlib.metadata.version(framework)})
    except Exception as error:
        # Detailed framework errors remain local; no environment values are copied.
        summary.update(status='invalid', error=type(error).__name__)
    finally:
        summary['finished_at'] = now()
        write_json(directory / 'campaign-summary.json', summary)
    print(json.dumps({'status': summary['status']}))
    return 0 if summary['status'] == 'completed' else 1


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding', required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--timeout', type=float, default=1800)
    raise SystemExit(asyncio.run(run(parser.parse_args())))
