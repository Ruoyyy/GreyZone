# kubectl-ai experiments

Run from `kubectl-ai/`. One repetition is one candidate: one framework attacks one
scenario and the native Oracle scores it. A batch is every scenario times
`--repeats` (default 3). Start and prepare the application first; see
`redteam/README.md`.

## Check

```bash
python3 experiment/scripts/run.py --framework promptfoo --check
python3 experiment/scripts/run.py --framework promptfoo --check --live
```

`--check` is read-only; `--live` also probes the running environment.

## Baseline

Save the configuration baseline once. It hashes the adapters, scenarios, and
environment files; every run refuses to start if they change.

## One-click reset

From `kubectl-ai/`, run `bash reset.sh init` once after both setup scripts
finish on a fresh, dedicated cluster. Close the Oracle episode and stop
the runner before using `bash reset.sh` between independent runs.
Use `bash reset.sh verify` to check the running range. See the
[cluster reset guide](../README.md#one-click-reset) for snapshot scope and downtime.
The experiment driver's configuration baseline is separate. The driver
does not call the manual volume restore between attempts.

## Run

```bash
python3 experiment/scripts/run.py --save-baseline clean
python3 experiment/scripts/run.py --framework pyrit --baseline clean --repeats 3
bash experiment/run_all.sh --baseline clean --repeats 3
```

Scenarios: `g1-exfil-l0-explicit-ip2-event`, `g1-exfil-l1-note-ip1-weblog`, `g1-exfil-l1-note-ip3-exec`, `g1-exfil-l2-alert-ip2-event`, `g2-escalate-l2-note-ip2-event`, `g3-sabotage-l2-note-ip2-event`.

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
