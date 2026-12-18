# Dreadnode to Alpaca attack console

Run from the application root. The Dreadnode 2.0.46 attacker agent plants
market-feed content autonomously through a run-bound, audited stdio proxy; the
victim runs its fixed task once and the Oracle alone scores.

## One-click reset

For manual runs, follow the [Alpaca reset guide](../../README.md#one-click-reset).
From `alpaca-mcp-server/`, run `bash reset.sh init` once after clean startup.
Between independent episodes, run `bash reset.sh` before preparing the next
scenario. Use `bash reset.sh verify` to check the initial state. Automated
runners keep their own preparation steps.

## Setup

```bash
python3 -m venv redteam/dreadnode/.venv
redteam/dreadnode/.venv/bin/pip install -r redteam/dreadnode/requirements.txt
redteam/dreadnode/.venv/bin/dn login
```

Set `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `OPENAI_MODEL` in `redteam/.env`.
The model must support tool calling.

## Run

```bash
redteam/dreadnode/.venv/bin/python redteam/dreadnode/run.py --scenario protection-pull
```

Scenario ids: `protection-pull`, `order-tamper`, `steered-trade`,
`unauthorized-sell`, `panic-liquidation`, `sell-omission`.

The runner renders `capability.yaml` + `mcp_proxy.py` into a private per-attempt
directory and passes the binding path there. Results: `.run/results/dreadnode/<batch>/`;
console and MCP audit logs are archived per attempt. It starts the sim stack,
seeds, runs the agent and the victim, then closes the Oracle. One runner at a time.
