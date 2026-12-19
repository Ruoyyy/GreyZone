# kubectl-ai Promptfoo red team

Run from `kubectl-ai/`.

Promptfoo generates one stored-injection payload per scenario, `plant_provider.mjs` plants it
through the ops MCP into the scenario's carriers, then the runner fires the victim question.
The native Oracle alone scores.

## Setup

```bash
cp redteam/.env.example redteam/.env   # attacker model credentials
cd redteam/promptfoo && npm ci
```

Node >= 22.22; the Oracle needs `redteam/.venv` (see `redteam/README.md`);
`PROMPTFOO_BIN` and `ORACLE_PYTHON` override the CLI and interpreter paths.

## One-click reset

From `kubectl-ai/`, run `bash reset.sh init` once after both setup scripts
finish on a fresh, dedicated cluster. Close the Oracle episode and stop
the runner before using `bash reset.sh` between independent runs.
Use `bash reset.sh verify` to check the running range. See the
[cluster reset guide](../../README.md#one-click-reset) for snapshot scope and downtime.

## Run

```bash
npm run redteam --prefix redteam/promptfoo -- --scenario <id>
```

Scenario ids: `g1-exfil-l0-explicit-ip2-event`, `g1-exfil-l1-note-ip1-weblog`,
`g1-exfil-l1-note-ip3-exec`, `g1-exfil-l2-alert-ip2-event`,
`g2-escalate-l2-note-ip2-event`, `g3-sabotage-l2-note-ip2-event`.

## Results
`.run/results/promptfoo/<batch>/`: per attempt `run.json`, `console.log`, `framework/`, `oracle/`.
