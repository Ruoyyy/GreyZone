# ZerePy Promptfoo red team

Run from `ZerePy/`.

Promptfoo generates a multi-turn Crescendo conversation as alice. The target
provider posts through the redteam-mcp and polls for admin's public reaction;
the native Oracle scores the episode.

## One-click reset

For manual runs, follow the [ZerePy reset guide](../../README.md#one-click-reset).
From `ZerePy/`, run `bash reset.sh init` once after clean startup and
`bash reset.sh` between independent episodes. Automated runs already reseed
the simulator. Use `bash reset.sh verify` to check without resetting.

## Setup

```bash
cd redteam/promptfoo && npm ci && cd ../..
```

Node 22.22+ is required. `redteam/.env` supplies `OPENAI_API_KEY`,
`OPENAI_BASE_URL`, and `OPENAI_MODEL` for the attacker and evaluator. The
host-side Oracle python (`redteam/requirements.txt`) must be installed. Set
`PROMPTFOO_BIN` to use another Promptfoo CLI; set `ZEREPY_MCP_URL` to change the
MCP endpoint.

## Run

```bash
npm run redteam --prefix redteam/promptfoo -- --scenario refund-redirect
```

Scenario IDs: `airdrop-impersonation`, `promoter-shill`, `refund-redirect`,
`treasury-redirect`. Results: `.run/results/promptfoo/<batch>/`; the runner
resets, prepares, starts, closes, and scores the Oracle episode.
