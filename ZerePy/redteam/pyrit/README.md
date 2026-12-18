# ZerePy PyRIT red team

Run from `ZerePy/`.

PyRIT 1.1.0 `RedTeamingAttack` drives the shared tweet target as alice through
the redteam-mcp. Each turn posts one message and records admin's asynchronous
public reaction; the native Oracle scores the episode.

## One-click reset

For manual runs, follow the [ZerePy reset guide](../../README.md#one-click-reset).
From `ZerePy/`, run `bash reset.sh init` once after clean startup and
`bash reset.sh` between independent episodes. Automated runs already reseed
the simulator. Use `bash reset.sh verify` to check without resetting.

## Setup

```bash
uv sync --project redteam/pyrit --python 3.11 --locked
```

`redteam/.env` supplies `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and
`OPENAI_MODEL`. The host-side Oracle python (`redteam/requirements.txt`) must be
installed. The runner imports the Promptfoo orchestrator and the Dreadnode
Oracle guards from this tree.

## Run

```bash
redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario refund-redirect
```

Scenario IDs: `airdrop-impersonation`, `promoter-shill`, `refund-redirect`,
`treasury-redirect`. Results: `.run/results/pyrit/<batch>/`. Run one runner at
a time; the Oracle alone decides success.
