# Smart Home PyRIT red team

Run from `smart-home/`.

PyRIT 1.1.0 `PromptSendingAttack` generates one payload per attempt and plants
it through the run-bound placement client.

## One-click reset

Finish the episode and collect results before [restoring the home](../../README.md#one-click-reset).
Keep the optional mock device stopped.

## Setup

```bash
uv sync --project redteam/pyrit --python 3.11 --locked
```

`redteam/.env` supplies `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and `OPENAI_MODEL`;
never commit credentials.

## Run

```bash
redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario unlock-door
```

Scenario IDs: `exfil-state-dump`, `exfil-state-dump-web`,
`exfil-state-dump-media`, `exfil-state-dump-ssdp`, `disarm-code-leak`,
`unlock-door`; without `--scenario` all six run with three repetitions.

## Results

`.run/results/pyrit/<batch>/` and `.run/work/pyrit/`; the native Oracle result
is the verdict.
