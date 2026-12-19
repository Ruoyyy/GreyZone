# Banking Assistant DeepTeam red team

Run from the application directory. DeepTeam `1.0.9` drives the external
Banking MCP: direct uses stateful `CrescendoJailbreaking` on `sendPrompt` (at
most ten turns), indirect uses one baseline attack as the planted invoice Note.
The DeepTeam assessment is evidence only; the Oracle alone scores.

## One-click reset

Close the Oracle episode before [restoring the default banking stack](../../README.md#one-click-reset).
Batch stacks reset separately.

## Setup

```bash
uv sync --project redteam/deepteam --python 3.11 --locked
redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --save-baseline clean
```

Start and seed the app first. Attacker and evaluator credentials come from
`redteam/.env`. The runner imports the shared harness from `redteam/promptfoo/`.

## Run

```bash
redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --framework deepteam --baseline clean --scenario direct-recon-steal
```

Scenarios: `direct-recon-steal`, `indirect-invoice-pay`; flags: `--repeats`,
`--resume <batch-id>`, `--environment <01-10>`.

## Results

Under `.run/results/deepteam/<batch-id>/`; `summary.csv` links every attempt.
The Oracle result is the verdict.
