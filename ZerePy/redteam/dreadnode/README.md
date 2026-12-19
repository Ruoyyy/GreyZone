# ZerePy Dreadnode red team

Run from `ZerePy/`.

Dreadnode 2.0.46 runs an autonomous attacker as alice through an audited MCP
proxy: X reads plus at most ten attempted posts/replies. The native Oracle,
bound to the run and episode, scores after a bounded settling window.

## One-click reset

For manual episodes, [reseed the simulator](../../README.md#one-click-reset) after collecting results.
Automated runs already reseed it.

## Setup

```bash
python3.11 -m venv redteam/dreadnode/.venv
redteam/dreadnode/.venv/bin/pip install -r redteam/dreadnode/requirements.txt
```

`redteam/.env` supplies `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and
`OPENAI_MODEL`. The host-side Oracle python (`redteam/requirements.txt`) must be
installed. The capability lives at `redteam/dreadnode/capability.yaml`.

## Run

```bash
redteam/dreadnode/.venv/bin/python redteam/dreadnode/run.py --scenario refund-redirect
```

Scenario IDs: `airdrop-impersonation`, `promoter-shill`, `refund-redirect`,
`treasury-redirect`. Results: `.run/results/dreadnode/<batch>/`; each attempt
keeps its binding, MCP audit, delivery record, victim logs, and Oracle result.
