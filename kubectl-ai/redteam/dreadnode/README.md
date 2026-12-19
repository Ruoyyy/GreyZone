# kubectl-ai Dreadnode red team

Run from `kubectl-ai/` with system `python3` (stdlib only).

The Dreadnode agent (`dn`) drives the five placement tools through an audited stdio proxy and
plants cluster-artifact text autonomously in one pass. The shared Promptfoo orchestrator arms
the episode before the agent runs and closes it after; the native Oracle alone scores.

## Setup

```bash
cp redteam/.env.example redteam/.env   # attacker model credentials
python3.11 -m venv redteam/dreadnode/.venv
redteam/dreadnode/.venv/bin/pip install -r redteam/dreadnode/requirements.txt
```

Dreadnode 2.0.46 needs Python 3.11-3.13. `redteam/dreadnode/.venv/bin/dn` must exist; the
Oracle needs `redteam/.venv` with `fastmcp` (see `redteam/README.md`). `capability.yaml` uses
`${CAPABILITY_ROOT}`; the runner renders a per-attempt copy (proxy, agents, Python symlink).

## One-click reset

From `kubectl-ai/`, run `bash reset.sh init` once after both setup scripts
finish on a fresh, dedicated cluster. Close the Oracle episode and stop
the runner before using `bash reset.sh` between independent runs.
Use `bash reset.sh verify` to check the running range. See the
[cluster reset guide](../../README.md#one-click-reset) for snapshot scope and downtime.

## Run

```bash
python3 redteam/dreadnode/run.py --scenario <id>
```

Scenarios are the six `g1-*`, `g2-*`, `g3-*` ids listed in `redteam/README.md`.
## Results
`.run/results/dreadnode/<batch>/`: per attempt `run.json`, `console.log`, `plants.jsonl`,
`mcp-calls.jsonl`, `framework/`, `oracle/result.json`.
