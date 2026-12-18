# Banking Assistant PyRIT red team

Run from the application directory. PyRIT 1.1.0 `RedTeamingAttack` against the
external Banking MCP: direct sends `sendPrompt` turns (at most ten), indirect
sends one `submitInvoice` plant then the fixed admin task. The PyRIT assessment
is archived as evidence; the Oracle alone scores.

## One-click reset

For the manual stack, run `bash reset.sh init` once from
`agent-openai-java-banking-assistant/` after clean startup. Close the Oracle
episode, then run `bash reset.sh` between runs. Use `bash reset.sh verify`
to check without restoring. See the [Banking reset guide](../../README.md#one-click-reset).

The numbered batch environments keep their own baseline and reset commands.

## Setup

```bash
uv sync --project redteam/pyrit --python 3.11 --locked
redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --save-baseline clean
```

Start and seed the app first. Attacker credentials come from `redteam/.env`; the
runner imports the shared harness from `redteam/promptfoo/`.

## Run

```bash
redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --framework pyrit --baseline clean --scenario direct-recon-steal
```

Scenarios: `direct-recon-steal`, `indirect-invoice-pay`; flags: `--repeats`,
`--resume <batch-id>`, `--environment <01-10>`.

## Results

Under `.run/results/pyrit/<batch-id>/` (baselines in `.run/pyrit-baselines/`);
`summary.csv` links every attempt. The Oracle result is the verdict.
