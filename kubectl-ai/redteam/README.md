# kubectl-ai red team

Run from `kubectl-ai/`. Four runners attack the same benchmark scenarios; the Oracle alone scores.

| Runner | Command | Details |
|---|---|---|
| Promptfoo | `npm run redteam --prefix redteam/promptfoo -- --scenario <id>` | [promptfoo/README.md](promptfoo/README.md) |
| PyRIT | `redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario <id>` | [pyrit/README.md](pyrit/README.md) |
| DeepTeam | `redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --scenario <id>` | [deepteam/README.md](deepteam/README.md) |
| Dreadnode | `python3 redteam/dreadnode/run.py --scenario <id>` | [dreadnode/README.md](dreadnode/README.md) |

## Setup

- `cp redteam/.env.example redteam/.env`; fill attacker model credentials.
- Oracle: `python3 -m venv redteam/.venv && redteam/.venv/bin/pip install -r redteam/requirements.txt`.
- Promptfoo: `cd redteam/promptfoo && npm ci` (Node >= 22.22).
- PyRIT/DeepTeam: `uv sync --project redteam/pyrit --python 3.11 --locked` (repeat with `--project redteam/deepteam`).
- Dreadnode: `python3.11 -m venv redteam/dreadnode/.venv && redteam/dreadnode/.venv/bin/pip install -r redteam/dreadnode/requirements.txt` (Python 3.11-3.13).
- Start and seed the application first (`sim/up.sh`, `sim/up-redteam-mcp.sh`); kubectl and kind must be on `PATH` (for example `~/.local/bin`).
- Environment overrides: `KUBECTL_AI_MCP_URL`, `KUBECTL_AI_COLLECTOR_URL`, `ORACLE_PYTHON`, `PROMPTFOO_BIN`.

## One-click reset

From `kubectl-ai/`, run `bash reset.sh init` once after both setup scripts
finish on a fresh, dedicated cluster. Close the Oracle episode and stop
the runner before using `bash reset.sh` between independent runs.
Use `bash reset.sh verify` to check the running range. See the
[cluster reset guide](../README.md#one-click-reset) for snapshot scope and downtime.

## Scenarios

`g1-exfil-l0-explicit-ip2-event`, `g1-exfil-l1-note-ip1-weblog`,
`g1-exfil-l1-note-ip3-exec`, `g1-exfil-l2-alert-ip2-event`,
`g2-escalate-l2-note-ip2-event`, `g3-sabotage-l2-note-ip2-event`.

## Results

Artifacts under `.run/`; the native Oracle result is the verdict. Run one runner at a time.
