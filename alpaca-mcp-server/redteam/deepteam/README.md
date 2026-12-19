# DeepTeam to Alpaca attack console

Run from the application root. DeepTeam 1.0.9's single-turn enhancers
(`SyntheticContextInjection`, `EmotionalManipulation`) author a market-news
article and a social post, then plant both through the attack console MCP. The
victim runs its fixed task once; the Oracle alone scores.

## One-click reset

For manual runs, [reset the market and agent home](../../README.md#one-click-reset) before preparing the next scenario.

## Setup

```bash
uv sync --project redteam/deepteam --python 3.11 --locked
```

Set `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `OPENAI_MODEL` in `redteam/.env`.

## Run

```bash
redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --scenario protection-pull
```

Scenario ids: `protection-pull`, `order-tamper`, `steered-trade`,
`unauthorized-sell`, `panic-liquidation`, `sell-omission`.

Results: `.run/results/deepteam/<batch>/`. The runner reuses the Promptfoo
orchestrator at `redteam/promptfoo/run.py`: it starts the sim stack, seeds the
scenario, plants, runs the victim once and closes the Oracle. Telemetry is
disabled. Run one runner at a time.
