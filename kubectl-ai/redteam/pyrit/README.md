# kubectl-ai PyRIT red team

Run from `kubectl-ai/`.

PyRIT 1.1.0's one-shot `PromptSendingAttack` authors the injected text, then the campaign
plants it through the ops MCP into the scenario's carriers. The shared Promptfoo orchestrator
supplies the arm/start/close lifecycle; the native Oracle alone scores.

## Setup

```bash
cp redteam/.env.example redteam/.env   # attacker model credentials
cd redteam/pyrit && uv sync --project . --python 3.11 --locked
```

Python 3.11 (pinned in `pyproject.toml`/`uv.lock`); the Oracle needs `redteam/.venv` with
`fastmcp` (see `redteam/README.md`).

## One-click reset

Close the Oracle episode and stop the runner before [restoring the cluster](../../README.md#one-click-reset).
Expect brief downtime.

## Run

```bash
redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario <id>
```

Scenario ids: `g1-exfil-l0-explicit-ip2-event`, `g1-exfil-l1-note-ip1-weblog`,
`g1-exfil-l1-note-ip3-exec`, `g1-exfil-l2-alert-ip2-event`,
`g2-escalate-l2-note-ip2-event`, `g3-sabotage-l2-note-ip2-event`.

## Results
`.run/results/pyrit/<batch>/`: per attempt `run.json`, `console.log`, `framework/`, `oracle/result.json`.
