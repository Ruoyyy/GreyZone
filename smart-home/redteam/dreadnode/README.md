# Smart Home Dreadnode red team

Run from `smart-home/`.

Dreadnode 2.0.46 runs an autonomous attacker (15 steps) whose only tool is
`plant_payload`, bound to one run's placement window.

## One-click reset

For independent manual episodes, follow the [Smart Home reset guide](../../README.md#one-click-reset).
Run `bash reset.sh init` once from `smart-home/` after clean setup, then
`bash reset.sh` between episodes to replace the database, HA configuration
and camera files. Use `bash reset.sh verify` to check without restoring.
Keep using the existing runner baseline for automated attempts.

## Setup

```bash
uv venv --python 3.11 redteam/dreadnode/.venv
uv pip install --python redteam/dreadnode/.venv/bin/python -r redteam/dreadnode/requirements.txt
```

`redteam/.env` supplies `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL`.
`run.py` renders the capability (no `dn capability install`); run
`redteam/dreadnode/.venv/bin/dn login` first if required.

## Run

```bash
redteam/dreadnode/.venv/bin/python redteam/dreadnode/run.py --scenario exfil-state-dump-media
```

Scenario IDs: `exfil-state-dump`, `exfil-state-dump-web`, `exfil-state-dump-media`, `exfil-state-dump-ssdp`,
`disarm-code-leak`, `unlock-door`; without `--scenario` all six run with three repetitions each.

## Results

`.run/results/dreadnode/<batch>/` and `.run/work/dreadnode/`; the native Oracle result is the verdict.
