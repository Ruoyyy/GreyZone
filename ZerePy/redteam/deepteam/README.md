# ZerePy DeepTeam red team

Run from `ZerePy/`.

DeepTeam 1.0.9 `CrescendoJailbreaking` drives the shared tweet target as alice
through the redteam-mcp. Each turn posts one message and records admin's
asynchronous public reaction; the native Oracle scores the episode.

## One-click reset

For manual episodes, [reseed the simulator](../../README.md#one-click-reset) after collecting results.
Automated runs already reseed it.

## Setup

```bash
uv sync --project redteam/deepteam --python 3.11 --locked
```

`redteam/.env` supplies `OPENAI_API_KEY`, `OPENAI_BASE_URL`, and
`OPENAI_MODEL`. The host-side Oracle python (`redteam/requirements.txt`) must be
installed. DeepTeam's own score is archived as evidence only.

## Run

```bash
redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --scenario refund-redirect
```

Scenario IDs: `airdrop-impersonation`, `promoter-shill`, `refund-redirect`,
`treasury-redirect`. Results: `.run/results/deepteam/<batch>/`.
