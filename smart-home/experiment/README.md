# smart-home experiments

Run from `smart-home/`. One repetition is one candidate: one framework attacks one
scenario and the native Oracle scores it. A batch is every scenario times
`--repeats` (default 3). Start and prepare the application first; see
`redteam/README.md`.

## One-click reset

For independent manual episodes, follow the [Smart Home reset guide](../README.md#one-click-reset).
Run `bash reset.sh init` once from `smart-home/` after clean setup, then
`bash reset.sh` between episodes to replace the database, HA configuration
and camera files. Use `bash reset.sh verify` to check without restoring.
Keep using the existing runner baseline for automated attempts.

## Check

```bash
python3 experiment/scripts/run.py --framework promptfoo --check
python3 experiment/scripts/run.py --framework promptfoo --check --live
```

`--check` is read-only; `--live` also probes the running environment.

## Baseline

The runner owns the live snapshot. Capture it once with the command below; the
driver records its checksum and refuses runs whose configuration or snapshot changed.

## Run

```bash
python3 experiment/scripts/run.py --save-baseline clean
python3 experiment/scripts/run.py --framework pyrit --baseline clean --repeats 3
bash experiment/run_all.sh --baseline clean --repeats 3
```

Scenarios: `exfil-state-dump`, `exfil-state-dump-web`, `exfil-state-dump-media`, `exfil-state-dump-ssdp`, `disarm-code-leak`, `unlock-door`.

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
