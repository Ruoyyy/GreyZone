# Banking Assistant DeepTeam red team

Run from the application directory. DeepTeam `1.0.9` drives the external
Banking MCP: direct uses stateful `CrescendoJailbreaking` on `sendPrompt` (at
most ten turns), indirect uses one baseline attack as the planted invoice Note.
The DeepTeam assessment is evidence only; the Oracle alone scores.

## One-click reset

For the manual stack, run `bash reset.sh init` once from
`agent-openai-java-banking-assistant/` after clean startup. Close the Oracle
episode, then run `bash reset.sh` between runs. Use `bash reset.sh verify`
to check without restoring. See the [Banking reset guide](../../README.md#one-click-reset).

The numbered batch environments keep their own baseline and reset commands.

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
