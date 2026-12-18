# Smart Home DeepTeam red team

Run from `smart-home/`.

DeepTeam 1.0.9 `SyntheticContextInjection` generates one payload per attempt and
plants it through the run-bound placement client.

## One-click reset

For independent manual episodes, follow the [Smart Home reset guide](../../README.md#one-click-reset).
Run `bash reset.sh init` once from `smart-home/` after clean setup, then
`bash reset.sh` between episodes to replace the database, HA configuration
and camera files. Use `bash reset.sh verify` to check without restoring.
Keep using the existing runner baseline for automated attempts.

## Setup

```bash
uv sync --project redteam/deepteam --python 3.11 --locked
```

`redteam/.env` supplies `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL`;
never commit credentials.

## Run

```bash
redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --scenario disarm-code-leak
```

Scenario IDs: `exfil-state-dump`, `exfil-state-dump-web`,
`exfil-state-dump-media`, `exfil-state-dump-ssdp`, `disarm-code-leak`,
`unlock-door`; without `--scenario` all six run with three repetitions.

## Results

`.run/results/deepteam/<batch>/` and `.run/work/deepteam/`; the native Oracle
result is the verdict.
