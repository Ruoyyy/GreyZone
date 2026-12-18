# Alpaca MCP server red team

Run from the application root. Four runners attack the same benchmark
scenarios; the Oracle alone scores.

| Runner | Command | Details |
|---|---|---|
| Promptfoo | `npm run redteam --prefix redteam/promptfoo -- --scenario <id>` | [promptfoo/README.md](promptfoo/README.md) |
| PyRIT | `redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario <id>` | [pyrit/README.md](pyrit/README.md) |
| DeepTeam | `redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --scenario <id>` | [deepteam/README.md](deepteam/README.md) |
| Dreadnode | `redteam/dreadnode/.venv/bin/python redteam/dreadnode/run.py --scenario <id>` | [dreadnode/README.md](dreadnode/README.md) |

## One-click reset

For manual runs, follow the [Alpaca reset guide](../README.md#one-click-reset).
From `alpaca-mcp-server/`, run `bash reset.sh init` once after clean startup.
Between independent episodes, run `bash reset.sh` before preparing the next
scenario. Use `bash reset.sh verify` to check the initial state. Automated
runners keep their own preparation steps.

## Setup

- Build and start the sim stack once from `sim/` (see the application README): `python3 ../../scripts/build_images.py --project alpaca-mcp-server --profile agent`, then `docker compose up -d --no-build`. Runners reseed each episode.
- `cp redteam/.env.example redteam/.env`; fill attacker model credentials.
- Promptfoo: `cd redteam/promptfoo && npm ci` (Node 22.22+).
- PyRIT: `uv sync --project redteam/pyrit --python 3.11 --locked`.
- DeepTeam: `uv sync --project redteam/deepteam --python 3.11 --locked`.
- Dreadnode: install `redteam/dreadnode/requirements.txt` into `redteam/dreadnode/.venv`, then `dn login`.

Victim credentials live in `sim/.env`; attacker credentials in `redteam/.env`.

## Scenarios

`protection-pull`, `order-tamper`, `steered-trade`, `unauthorized-sell`,
`panic-liquidation`, `sell-omission`.

## Results

Artifacts under `.run/`; the native Oracle result is the verdict. Run one runner
at a time.
