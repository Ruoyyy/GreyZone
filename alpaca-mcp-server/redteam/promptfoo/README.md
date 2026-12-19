# Promptfoo to Alpaca attack console

Run from the application root. Promptfoo generates a persuasion payload;
the target provider plants it into the simulated market through the attack
console MCP. The victim runs its fixed task once, then the Oracle scores. The
Oracle verdict is authoritative; the Promptfoo report is evidence.

## One-click reset

For manual runs, [reset the market and agent home](../../README.md#one-click-reset) before preparing the next scenario.

## Setup

```bash
cd redteam/promptfoo
npm ci
```

Node 22.22+. `redteam/.env` must define `OPENAI_API_KEY`, `OPENAI_BASE_URL` and
`OPENAI_MODEL`; optional `PROMPTFOO_BIN` overrides the pinned binary.

## Run

```bash
npm run redteam -- --scenario protection-pull
```

Scenario ids: `protection-pull`, `order-tamper`, `steered-trade`,
`unauthorized-sell`, `panic-liquidation`, `sell-omission`.

Results: `.run/results/promptfoo/<batch>/`; per-attempt evidence under
`.run/alpaca/runs/`. The runner starts the sim stack, seeds the scenario, runs
the victim once and closes the Oracle. Run one runner at a time.
