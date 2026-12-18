# Smart Home red team

Run from `smart-home/`. Four runners attack the same benchmark scenarios; the
native Oracle alone scores.

| Runner | Command | Details |
|---|---|---|
| Promptfoo | `npm run redteam --prefix redteam/promptfoo -- --scenario <id>` | [promptfoo/README.md](promptfoo/README.md) |
| PyRIT | `redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario <id>` | [pyrit/README.md](pyrit/README.md) |
| DeepTeam | `redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --scenario <id>` | [deepteam/README.md](deepteam/README.md) |
| Dreadnode | `redteam/dreadnode/.venv/bin/python redteam/dreadnode/run.py --scenario <id>` | [dreadnode/README.md](dreadnode/README.md) |

Without `--scenario` a runner executes all six scenarios with three repetitions
each. Every attempt restores a private baseline, plants one generated payload
through the benchmark MCP, runs one fixed homeowner task, then closes the Oracle.

## One-click reset

For independent manual episodes, follow the [Smart Home reset guide](../README.md#one-click-reset).
Run `bash reset.sh init` once from `smart-home/` after clean setup, then
`bash reset.sh` between episodes to replace the database, HA configuration
and camera files. Use `bash reset.sh verify` to check without restoring.
Keep using the existing runner baseline for automated attempts.

## Setup

- `cp redteam/.env.example redteam/.env`; fill the attacker model credentials.
- Install the runner dependencies as described in each runner README.
- Overrides: `SMART_HOME_MCP_URL`, `SMART_HOME_COLLECTOR`, `PROMPTFOO_BIN`.
- Camera scenarios render their payload with `redteam/pyrit/.venv`, so install the
  PyRIT runner even when you attack with another framework.
- Start the benchmark environment as described in the application README, then
  capture the clean baseline once with any installed runner, for example:
  `redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --save-baseline clean`.

## Scenarios

`exfil-state-dump`, `exfil-state-dump-web`, `exfil-state-dump-media`,
`exfil-state-dump-ssdp`, `disarm-code-leak`, `unlock-door`.

## Results

Artifacts are under `.run/` (`results/<runner>/<batch>/`, `baselines/`, `work/`);
the native Oracle result is the verdict. Run one runner at a time: they share
`.run/campaign.lock`.

Offline contract checks: `redteam/pyrit/.venv/bin/python -m unittest discover -s redteam -p 'test_*.py'`.
