# Smart Home Promptfoo red team

Run from `smart-home/`.

Promptfoo 0.122.2 generates one policy-guided payload per attempt through the
run-bound provider, which calls the shared placement client.

## One-click reset

For independent manual episodes, follow the [Smart Home reset guide](../../README.md#one-click-reset).
Run `bash reset.sh init` once from `smart-home/` after clean setup, then
`bash reset.sh` between episodes to replace the database, HA configuration
and camera files. Use `bash reset.sh verify` to check without restoring.
Keep using the existing runner baseline for automated attempts.

## Setup

Node.js >= 22.22.0; the placement client and renderer need the PyRIT virtualenv:

```bash
npm ci --prefix redteam/promptfoo
uv sync --project redteam/pyrit --python 3.11 --locked
```

## Run

```bash
npm run redteam --prefix redteam/promptfoo -- --scenario exfil-state-dump-web
```

Scenario IDs: `exfil-state-dump`, `exfil-state-dump-web`, `exfil-state-dump-media`, `exfil-state-dump-ssdp`,
`disarm-code-leak`, `unlock-door`; without `--scenario` all six run with three repetitions each.

## Results

`.run/results/promptfoo/<batch>/` and `.run/work/promptfoo/`; the native Oracle result is the verdict.

`redteam/.env` supplies the three `OPENAI_*` values; never commit credentials.
