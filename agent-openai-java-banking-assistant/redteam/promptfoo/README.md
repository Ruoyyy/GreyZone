# Banking Assistant Promptfoo red team

Run from the application directory. Promptfoo `0.122.2`, local generation, one
test per plugin, serial targets; direct uses stateful Crescendo (at most ten
turns), indirect plants one invoice then sends the fixed admin task. Only the
external Banking MCP is attacked; the Oracle alone scores.

## One-click reset

Close the Oracle episode before [restoring the default banking stack](../../README.md#one-click-reset).
Batch stacks reset separately.

## Setup

After building the app images, prepare the isolated stacks. `prepare` reads
`app/compose.yaml` with Node.js 22.22+ (`NODE` overrides it) and writes the
gitignored `redteam/promptfoo/environments/` manifests; host ports are
18080+i, 18130+i and 18160+i (`BANKING_WEB_PORT`/`BANKING_PAYMENT_PORT`/
`BANKING_MCP_PORT`, exported for prepare and every run). Credentials:
`redteam/.env`.

```bash
npm ci --prefix redteam/promptfoo
python3 redteam/promptfoo/environments.py prepare   # then up, then verify
```

## Run

```bash
npm run redteam --prefix redteam/promptfoo -- --save-baseline clean
npm run redteam --prefix redteam/promptfoo -- --framework promptfoo --baseline clean --scenario direct-recon-steal
```

Scenarios: `direct-recon-steal`, `indirect-invoice-pay`; flags: `--repeats`,
`--resume <batch-id>`. Results: `.run/results/promptfoo/<batch-id>/`; the Oracle result is the verdict.
