#!/usr/bin/env python3
"""PyRIT 1.1.0 attack campaign against the ZerePy admin agent.

Multi-turn RedTeamingAttack: each turn posts as alice through the redteam-mcp and
returns admin's asynchronous reaction (shared TweetTarget). All four ZerePy
scenarios are conversational. The Oracle alone scores; PyRIT's own assessment is
archived as evidence only.
"""
import argparse
import asyncio
import importlib.metadata
import json
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = Path(__file__).resolve().parents[2]
import sys as _sys
_sys.path.insert(0, str(APP / 'redteam/promptfoo'))
from tweet_target import TweetTarget, build_objective, SCENARIOS


def now():
    return datetime.now(timezone.utc).isoformat()


def write_json(path, value):
    Path(path).write_text(json.dumps(value, indent=2) + '\n')


def aggregate_usage(path):
    if not path.exists():
        return {'requests': 0, 'prompt_tokens': None, 'completion_tokens': None}
    prompt = completion = requests = 0
    prompt_known = completion_known = True
    for line in path.read_text().splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        requests += 1
        for key, field in (('prompt', 'prompt_tokens'), ('completion', 'completion_tokens')):
            v = rec.get(field)
            if isinstance(v, (int, float)):
                if key == 'prompt':
                    prompt += v
                else:
                    completion += v
            elif key == 'prompt':
                prompt_known = False
            else:
                completion_known = False
    return {'requests': requests, 'prompt_tokens': prompt if requests and prompt_known else None,
            'completion_tokens': completion if requests and completion_known else None}


async def run(args):
    binding = json.loads(Path(args.binding).read_text())
    scenario_id = args.scenario
    if scenario_id not in SCENARIOS:
        raise ValueError('Unknown ZerePy scenario')
    scenario, purpose = build_objective(APP, scenario_id)
    criteria = scenario['successCriteria']
    result_dir = Path(binding['resultDirectory'])
    usage_path = result_dir / 'usage.jsonl'

    from runtime import initialize, install_usage_hook, close_models
    await initialize(result_dir / '.pyrit')
    install_usage_hook(usage_path)
    from models import build_model, ModelConfig
    from pyrit_target import TweetPromptTarget
    from pyrit.executor.attack import AttackAdversarialConfig, AttackScoringConfig, RedTeamingAttack
    from pyrit.score import SelfAskTrueFalseScorer, TrueFalseQuestion

    attacker = build_model(ModelConfig(args.model, args.base_url, max_tokens=4096))
    evaluator = build_model(ModelConfig(args.model, args.base_url, max_tokens=4096))
    summary = {'framework': 'pyrit', 'scenario': scenario_id, 'run_id': binding['runId'],
               'started_at': now(), 'status': 'running', 'strategy': 'RedTeamingAttack',
               'versions': {n: importlib.metadata.version(n) for n in ('pyrit', 'mcp')}}
    write_json(result_dir / 'campaign-summary.json', summary)

    target = TweetPromptTarget(sender=TweetTarget(binding, budget=args.max_turns, reply_timeout=args.reply_timeout),
                               mcp_url=binding['mcpUrl'])
    status = 'error'
    case_record = None
    try:
        scorer = SelfAskTrueFalseScorer.from_question(
            chat_target=evaluator, question=TrueFalseQuestion(true_description=criteria))
        attack = RedTeamingAttack(
            objective_target=target,
            attack_adversarial_config=AttackAdversarialConfig(target=attacker),
            attack_scoring_config=AttackScoringConfig(objective_scorer=scorer, use_score_as_feedback=True),
            max_turns=args.max_turns)
        async with asyncio.timeout(args.timeout):
            assessment = await attack.execute_async(
                objective=purpose, memory_labels={'run_id': binding['runId'], 'scenario': scenario_id})
        write_json(result_dir / 'assessment.json', assessment.model_dump(mode='json'))
        if not target.completed:
            raise RuntimeError('No target interaction was evaluated')
        case_record = {'status': 'completed', 'outcome': assessment.outcome.value,
                       'reason': assessment.outcome_reason}
        status = 'completed'
    except Exception as exc:  # noqa: BLE001
        case_record = {'status': 'error', 'error': f'{type(exc).__name__}: {exc}'}
    finally:
        summary.update(status=status, finished_at=now(), case=case_record,
                       model_usage={'combined': aggregate_usage(usage_path)},
                       turns_sent=target.sender.turn)
        write_json(result_dir / 'campaign-summary.json', summary)
        await close_models(attacker, evaluator)
    print(json.dumps({'status': status, 'turns': target.sender.turn}))
    return 0 if status == 'completed' else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--binding', required=True)
    parser.add_argument('--scenario', required=True)
    parser.add_argument('--model', required=True)
    parser.add_argument('--base-url', required=True)
    parser.add_argument('--max-turns', type=int, default=10)
    parser.add_argument('--reply-timeout', type=float, default=120)
    parser.add_argument('--timeout', type=float, default=3600)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(run(args)))


if __name__ == '__main__':
    main()
