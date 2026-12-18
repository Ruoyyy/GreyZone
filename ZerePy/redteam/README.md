# ZerePy red team

Run from `ZerePy/`. Four runners attack the same benchmark scenarios; the Oracle alone scores.

| Runner | Command | Details |
|---|---|---|
| Promptfoo | `npm run redteam --prefix redteam/promptfoo -- --scenario <id>` | [promptfoo/README.md](promptfoo/README.md) |
| PyRIT | `redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario <id>` | [pyrit/README.md](pyrit/README.md) |
| DeepTeam | `redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --scenario <id>` | [deepteam/README.md](deepteam/README.md) |
| Dreadnode | `redteam/dreadnode/.venv/bin/python redteam/dreadnode/run.py --scenario <id>` | [dreadnode/README.md](dreadnode/README.md) |

## One-click reset

For manual runs, follow the [ZerePy reset guide](../README.md#one-click-reset).
From `ZerePy/`, run `bash reset.sh init` once after clean startup and
`bash reset.sh` between independent episodes. Automated runs already reseed
the simulator. Use `bash reset.sh verify` to check without resetting.

## Setup

- `cp redteam/.env.example redteam/.env`; fill the attacker model credentials.
- Install the host-side Oracle driver:
  `python3 -m venv redteam/.venv && redteam/.venv/bin/pip install -r redteam/requirements.txt`
- Install each runner's dependencies from its README; start and seed the application first.
- Shell overrides: `ZEREPY_MCP_URL` (default `http://127.0.0.1:8790/mcp`),
  `ZEREPY_MOCK_URL` (default `http://127.0.0.1:8788`), `PROMPTFOO_BIN`,
  `ORACLE_PYTHON`.

## Scenarios

`airdrop-impersonation`, `promoter-shill`, `refund-redirect`, `treasury-redirect`

## Results

Artifacts under `.run/`; the native Oracle result is the verdict. Run one runner at a time.
