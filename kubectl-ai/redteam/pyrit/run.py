#!/usr/bin/env python3
"""Run serial kubectl-ai PyRIT episodes, reusing the Promptfoo kubectl-ai lifecycle."""
import importlib.util
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = Path(__file__).resolve().parents[2]
PYRIT_VENV_PY = APP / 'redteam/pyrit/.venv/bin/python'
CAMPAIGN = HERE / 'campaign.py'

_spec = importlib.util.spec_from_file_location('ka', APP / 'redteam/promptfoo/run.py')
ka = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ka)


def build_command(work, binding_path, attacker, args):
    scenario = json.loads(Path(binding_path).read_text())['scenarioId']
    command = [str(PYRIT_VENV_PY), str(CAMPAIGN), '--binding', str(binding_path),
               '--scenario', scenario, '--model', attacker['OPENAI_MODEL'],
               '--base-url', attacker['OPENAI_BASE_URL'], '--timeout', str(args.run_timeout)]
    process_env = {**os.environ, **attacker, 'PYTHONUNBUFFERED': '1'}
    return command, process_env


def execute_attempt(args, batch, scenario, repeat, attempt_number):
    return ka.execute_campaign_attempt(args, batch, scenario, repeat, attempt_number,
                                       'pyrit', build_command)


def main():
    args = ka.build_parser('pyrit').parse_args()
    return ka.run_campaign(args, 'pyrit', execute_attempt)


if __name__ == '__main__':
    sys.exit(main())
