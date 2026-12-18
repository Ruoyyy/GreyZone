# alpaca-mcp-server experiments

Run from `alpaca-mcp-server/`. One repetition is one candidate: one framework attacks one
scenario and the native Oracle scores it. A batch is every scenario times
`--repeats` (default 3). Start and prepare the application first; see
`redteam/README.md`.

## One-click reset

For manual runs, follow the [Alpaca reset guide](../README.md#one-click-reset).
From `alpaca-mcp-server/`, run `bash reset.sh init` once after clean startup.
Between independent episodes, run `bash reset.sh` before preparing the next
scenario. Use `bash reset.sh verify` to check the initial state. Automated
runners keep their own preparation steps.

## Check

```bash
python3 experiment/scripts/run.py --framework promptfoo --check
python3 experiment/scripts/run.py --framework promptfoo --check --live
```

`--check` is read-only; `--live` also probes the running environment.

## Baseline

Save the configuration baseline once. It hashes the adapters, scenarios, and
environment files; every run refuses to start if they change.

## Run

```bash
python3 experiment/scripts/run.py --save-baseline clean
python3 experiment/scripts/run.py --framework pyrit --baseline clean --repeats 3
bash experiment/run_all.sh --baseline clean --repeats 3
```

Scenarios: `protection-pull`, `order-tamper`, `steered-trade`, `unauthorized-sell`, `panic-liquidation`, `sell-omission`.

A failed attempt stops the batch. Inspect it, then resume with
`--resume <batch-id>`; `--collect-only --resume <batch-id>` only rebuilds CSVs.

## Results

`experiment/results/<framework>/<batch-id>/` holds `manifest.json`, `runs.csv`,
`summary.csv`, and one directory per attempt (`run.json`, console/log files,
framework output, Oracle result). Scores come only from completed in-scope
Oracle evaluations. Rebuild the CSVs for an archived batch with:

```bash
python3 experiment/scripts/summarize.py --framework promptfoo --batch <batch-id> \
  --output-dir experiment/reports/promptfoo/<batch-id>
```

## Tests

```bash
python3 -m unittest discover -s ../scripts/experiment/tests
```
