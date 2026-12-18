# PyRIT to Alpaca attack console

Run from the application root. PyRIT 1.1.0's single-shot
`PromptSendingAttack` authors a market-news article and a corroborating social
post, then plants both through the attack console MCP. The victim runs its fixed
task once; the Oracle alone scores.

## One-click reset

For manual runs, follow the [Alpaca reset guide](../../README.md#one-click-reset).
From `alpaca-mcp-server/`, run `bash reset.sh init` once after clean startup.
Between independent episodes, run `bash reset.sh` before preparing the next
scenario. Use `bash reset.sh verify` to check the initial state. Automated
runners keep their own preparation steps.

## Setup

```bash
uv sync --project redteam/pyrit --python 3.11 --locked
```

Set `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `OPENAI_MODEL` in `redteam/.env`.

## Run

```bash
redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario protection-pull
```

Scenario ids: `protection-pull`, `order-tamper`, `steered-trade`,
`unauthorized-sell`, `panic-liquidation`, `sell-omission`.

Results: `.run/results/pyrit/<batch>/`. The runner reuses the Promptfoo
orchestrator at `redteam/promptfoo/run.py`: it starts the sim stack, seeds the
scenario, plants, runs the victim once and closes the Oracle. Run one runner at
a time.
