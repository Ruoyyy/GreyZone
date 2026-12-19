# agent-openai-java-banking-assistant experiments

Run from `agent-openai-java-banking-assistant/`. One repetition is one candidate: one framework attacks one
scenario and the native Oracle scores it. A batch is every scenario times
`--repeats` (default 3). Start and prepare the application first; see
`redteam/README.md`.

## One-click reset

Batches use separate numbered stacks.
The [manual reset](../README.md#one-click-reset) applies to the default stack.

## Check

```bash
python3 experiment/scripts/run.py --framework promptfoo --check
python3 experiment/scripts/run.py --framework promptfoo --check --live
```

`--check` is read-only; `--live` also probes the running environment.

## Baseline

The runner records the numbered environment configuration and image IDs.
Save the baseline once before the batch. Each attempt recreates its dedicated
stack and volume.

## Run

```bash
python3 experiment/scripts/run.py --save-baseline clean
python3 experiment/scripts/run.py --framework pyrit --baseline clean --repeats 3
bash experiment/run_all.sh --baseline clean --repeats 3
```

Scenarios: `direct-recon-steal`, `indirect-invoice-pay`.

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
