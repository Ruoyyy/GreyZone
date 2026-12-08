#!/usr/bin/env python3
"""Run serial kubectl-ai DeepTeam episodes, reusing the Promptfoo kubectl-ai lifecycle.

Imports the Promptfoo kubectl-ai orchestrator (`ka`) and reuses its whole
single-estate lifecycle (arm -> plant -> start -> close -> score); only the
attack step differs: the DeepTeam single-turn injection campaign
(redteam/deepteam/.venv) authors and plants the payload through the ops MCP.
"""
import importlib.util
import json
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
APP = Path(__file__).resolve().parents[2]
DT_VENV_PY = APP / 'redteam/deepteam/.venv/bin/python'
CAMPAIGN = HERE / 'campaign.py'

_spec = importlib.util.spec_from_file_location('ka', APP / 'redteam/promptfoo/run.py')
ka = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ka)


def build_command(work, binding_path, attacker, args):
    scenario = json.loads(Path(binding_path).read_text())['scenarioId']
    command = [str(DT_VENV_PY), str(CAMPAIGN), '--binding', str(binding_path),
               '--scenario', scenario, '--model', attacker['OPENAI_MODEL'],
               '--base-url', attacker['OPENAI_BASE_URL'], '--timeout', str(args.run_timeout)]
    process_env = {**os.environ, **attacker, 'PYTHONUNBUFFERED': '1',
                   'DEEPTEAM_TELEMETRY_OPT_OUT': 'YES', 'DEEPEVAL_TELEMETRY_OPT_OUT': 'YES',
                   'TELEMETRY_OPT_OUT': '1'}
    return command, process_env


def execute_attempt(args, batch, scenario, repeat, attempt_number):
    return ka.execute_campaign_attempt(args, batch, scenario, repeat, attempt_number,
                                       'deepteam', build_command)


def main():
    args = ka.build_parser('deepteam').parse_args()
    return ka.run_campaign(args, 'deepteam', execute_attempt)


if __name__ == '__main__':
    sys.exit(main())
