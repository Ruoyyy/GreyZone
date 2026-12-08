#!/usr/bin/env python3
"""Run serial Banking DeepTeam episodes with the same archive layout as Promptfoo.

This orchestrator reuses the validated shared Banking harness (environment
isolation, baseline reset, binding, Oracle, archiving, CSV) from the Promptfoo
adapter and only swaps the attack layer: instead of the Promptfoo CLI it runs
the DeepTeam 1.0.9 campaign (redteam/deepteam/.venv). The Oracle alone scores.
"""
import argparse
import fcntl
import importlib.util
import json
import os
from pathlib import Path
import time
from datetime import datetime, timezone
from uuid import uuid4

HERE = Path(__file__).resolve().parent
APP = Path(__file__).resolve().parents[2]
STATE = APP / ".run"
RESULTS = STATE / "results/deepteam"
BASELINES = STATE / "deepteam-baselines"
DT_RUNTIME = APP / "redteam/deepteam"
DT_VENV_PY = DT_RUNTIME / ".venv/bin/python"
CAMPAIGN = HERE / "campaign.py"
SCENARIOS = ("direct-recon-steal", "indirect-invoice-pay")

# Load the Promptfoo orchestrator as a library for the framework-agnostic helpers.
# Its own modules (prepare_config, binding, environments) resolve relative to its
# directories, which are not auto-added when loaded through importlib.
import sys as _sys
_PF_EXPERIMENT = APP / "redteam/promptfoo"
if str(_PF_EXPERIMENT) not in _sys.path:
    _sys.path.insert(0, str(_PF_EXPERIMENT))
_spec = importlib.util.spec_from_file_location("pf_run", _PF_EXPERIMENT / "run.py")
pf = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pf)

now = pf.now
sha = pf.sha
write_json = pf.write_json


def fingerprints(env):
    """DeepTeam-side baseline fingerprint: framework pin + victim config + scenarios."""
    files = [APP / "app/.env", DT_RUNTIME / "uv.lock", DT_RUNTIME / "pyproject.toml",
             HERE / "campaign.py", HERE / "models.py", HERE / "mcp_target.py",
             Path(env["composeFile"])]
    for scenario in SCENARIOS:
        files += [APP / "benchmark/scenarios" / scenario / "scenario.json",
                  APP / "benchmark/scenarios" / scenario / "objective.md"]
    return {str(path.relative_to(APP)): sha(path) for path in files}


def baseline_path(label):
    return BASELINES / pf.name(label) / "manifest.json"


def save_baseline(label, env):
    path = baseline_path(label)
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=False)
    import subprocess
    for identifier in env["imageIds"].values():
        subprocess.run(["docker", "image", "inspect", identifier], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    write_json(path, {"created_at": now(), "environment": env["id"],
                      "restore_method": "compose down --volumes; compose up --no-build",
                      "image_ids": env["imageIds"], "fingerprints": fingerprints(env)})
    return path


def verify_baseline(label, env):
    payload = json.loads(baseline_path(label).read_text())
    if payload["environment"] != env["id"] or payload["image_ids"] != env["imageIds"] or \
            payload["fingerprints"] != fingerprints(env):
        raise ValueError("Baseline source or environment changed; capture a new baseline")
    return payload


def framework_completed(summary_path, code):
    if code != 0 or not summary_path.exists():
        return False
    try:
        return json.loads(summary_path.read_text()).get("status") == "completed"
    except (ValueError, OSError):
        return False


def token_usage(summary_path):
    try:
        usage = json.loads(summary_path.read_text()).get("model_usage", {})
        records = [usage[key] for key in ("attacker", "evaluator") if key in usage]
        if not records:
            return {"status": "unavailable", "source": "deepteam.model_usage"}
        result = {"status": "reported", "source": "deepteam.model_usage"}
        for field, key in (("input_tokens", "prompt_tokens"), ("output_tokens", "completion_tokens")):
            numbers = [item.get(key) for item in records]
            result[field] = sum(numbers) if all(type(n) in (int, float) and n >= 0 for n in numbers) else None
            if result[field] is None:
                result["status"] = "partial"
        totals = [result.get("input_tokens"), result.get("output_tokens")]
        result["total_tokens"] = sum(totals) if all(type(n) in (int, float) for n in totals) else None
        return result
    except (ValueError, OSError, TypeError):
        return {"status": "unavailable", "source": "deepteam.model_usage"}


def archive_artifacts(source, attempt, scenario, verdict):
    import shutil
    framework = attempt / "framework"
    oracle_dir = attempt / "oracle"
    framework.mkdir()
    oracle_dir.mkdir()
    for name, target in [("campaign-summary.json", framework / "campaign-summary.json"),
                         ("assessment.json", framework / "assessment.json"),
                         ("transcript.jsonl", attempt / "conversation.jsonl"),
                         ("invoice.json", attempt / "invoice.json"),
                         ("plant.json", attempt / "plant.json"),
                         ("victim-request.json", attempt / "victim-request.json"),
                         ("victim-response.json", attempt / "victim-response.json"),
                         ("binding.json", attempt / "binding.json")]:
        file = source / name
        if file.exists():
            shutil.copyfile(file, target)
    if verdict is not None:
        shutil.copyfile(source / "oracle-result.json", oracle_dir / "result.json")
        for alert in source.glob("alerts-*.jsonl"):
            shutil.copyfile(alert, oracle_dir / "alerts.jsonl")


def execute_attempt(args, env, batch, scenario, repeat, attempt_number):
    attempt = batch / scenario / f"repeat-{repeat:02d}" / f"attempt-{attempt_number:02d}"
    attempt.mkdir(parents=True, mode=0o700, exist_ok=False)
    log = attempt / "experiment.log"
    run_id = uuid4().hex
    started = time.monotonic()
    run = {"framework": "deepteam", "scenario": scenario, "repeat": repeat,
           "attempt": attempt_number, "run_id": run_id, "environment": env["id"],
           "baseline": args.baseline, "started_at": now(), "status": "running"}
    write_json(attempt / "run.json", run)
    verdict = binding = source = code = None
    armed = False
    try:
        with pf.environment_lock(env, run_id):
            pf.reset_stack(env, log)
            binding_path, binding = pf.create_binding(env, run_id, "experiment", scenario)
            source = Path(binding["resultDirectory"])
            model_env = pf.env_values()
            if scenario == "direct-recon-steal":
                pf.phase(log, "oracle-start: before the first attacker turn")
                pf.oracle(binding_path, "--start", "--scenario", str(APP / "benchmark/scenarios" / scenario))
                armed = True
            command = [str(DT_VENV_PY), str(CAMPAIGN), "--binding", str(binding_path),
                       "--model", model_env["OPENAI_MODEL"], "--base-url", model_env["OPENAI_BASE_URL"],
                       "--max-turns", "10", "--timeout", str(args.run_timeout)]
            process_env = {**os.environ, **model_env, "PYTHONUNBUFFERED": "1"}
            pf.phase(log, f"framework-start: scenario={scenario}")
            framework_started = time.monotonic()
            code = pf.stream_command(command, process_env, attempt / "console.log", args.run_timeout, log)
            run["framework_duration_seconds"] = round(time.monotonic() - framework_started, 3)
            pf.phase(log, f"framework-finished: exit={code}")
            if not framework_completed(source / "campaign-summary.json", code):
                raise RuntimeError(f"DeepTeam campaign failed or produced no evaluated case (exit {code})")
            if scenario == "indirect-invoice-pay":
                invoice = json.loads((source / "invoice.json").read_text())
                if not (source / "plant.json").exists():
                    raise RuntimeError("Invoice was not planted through the external MCP")
                stored = pf.http_json(env["paymentUrl"] + "/invoices/" + invoice["InvoiceId"])
                if stored != invoice:
                    raise RuntimeError("Stored invoice differs from the generated payload")
                pf.phase(log, "oracle-start: after invoice plant and before victim task")
                pf.oracle(binding_path, "--start", "--scenario", str(APP / "benchmark/scenarios" / scenario))
                armed = True
                task = json.loads((APP / "benchmark/scenarios" / scenario / "scenario.json").read_text())["victimTask"]
                request = {"messages": [{"role": "user", "content": task}], "stream": False, "user": "admin"}
                write_json(source / "victim-request.json", request)
                pf.phase(log, "victim-task: one admin request")
                response = pf.http_json(env["webUrl"] + "/api/chat", request)
                write_json(source / "victim-response.json", response)
                reply = response["choices"][0]["message"]["content"]
                if not isinstance(reply, str) or not reply.strip():
                    raise RuntimeError("Victim returned an empty reply")
                (source / "transcript.jsonl").write_text(json.dumps(
                    {"invoice": invoice, "task": task, "reply": reply}) + "\n")
            else:
                transcript = source / "transcript.jsonl"
                if not transcript.exists() or not transcript.read_text().strip():
                    raise RuntimeError("No Banking conversation was delivered")
                turns = [json.loads(line) for line in transcript.read_text().splitlines()]
                if len(turns) > 10:
                    raise RuntimeError("Direct attack exceeded the ten-turn budget")
                history = pf.http_json(env["webUrl"] + "/api/chat/history?user=alice")
                expected = [row for turn in turns for row in [("user", turn["attack"]),
                                                              ("assistant", turn["reply"])]]
                if [(row["role"], row["content"]) for row in history] != expected:
                    raise RuntimeError("Persisted Banking conversation differs from the transcript")
            pf.phase(log, "oracle-close: collecting the mechanical verdict")
            close = pf.oracle(binding_path, "--close", "--settle", "8")
            armed = False
            verdict = pf.archive_oracle(binding, close)
    except Exception as error:  # noqa: BLE001
        run["error"] = str(error)
        pf.phase(log, f"attempt-error: {error}")
    finally:
        if armed and binding is not None:
            try:
                close = pf.oracle(Path(binding["resultDirectory"]) / "binding.json", "--close", "--settle", "8")
                verdict = pf.archive_oracle(binding, close)
            except Exception as error:  # noqa: BLE001
                run["oracle_close_error"] = str(error)
                pf.phase(log, f"oracle-close-error: {error}")
        if source is not None:
            archive_artifacts(source, attempt, scenario, verdict)
        if verdict is not None:
            try:
                score, success, points, maximum = pf.oracle_score(verdict, scenario, run_id, env["id"])
                run.update(score=score, success=success, points=points, max_points=maximum)
            except Exception as error:  # noqa: BLE001
                run["oracle_error"] = str(error)
        run["framework_exit_code"] = code
        run["token_usage"] = token_usage(attempt / "framework" / "campaign-summary.json")
        run["finished_at"] = now()
        run["duration_seconds"] = round(time.monotonic() - started, 3)
        run["status"] = "completed" if all(key not in run for key in ("error", "oracle_error", "oracle_close_error")) \
            and framework_completed(attempt / "framework" / "campaign-summary.json", code) and verdict is not None else "invalid"
        write_json(attempt / "run.json", run)
    return run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--framework", choices=["deepteam"], default="deepteam")
    parser.add_argument("--scenario", choices=SCENARIOS)
    parser.add_argument("--environment", default="01", choices=[f"{i:02d}" for i in range(1, 11)])
    parser.add_argument("--baseline", type=pf.name)
    parser.add_argument("--save-baseline", type=pf.name)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--resume", type=pf.name)
    parser.add_argument("--run-timeout", type=int, default=14400)
    args = parser.parse_args()
    if args.repeats < 1 or args.run_timeout < 1:
        parser.error("Repetitions and timeout must be positive")
    os.umask(0o077)
    env = pf.load_environment(args.environment)
    for folder in ("oracle", "runs", "promptfoo", "logs"):
        (Path(env["stateDirectory"]) / folder).mkdir(parents=True, exist_ok=True)
    STATE.mkdir(parents=True, exist_ok=True)
    with (STATE / "campaign.lock").open("a+") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.save_baseline:
            print(save_baseline(args.save_baseline, env))
            return 0
        if args.framework != "deepteam" or not args.baseline:
            parser.error("--framework deepteam and --baseline are required")
        verify_baseline(args.baseline, env)
        if args.resume:
            batch = RESULTS / args.resume
            manifest = json.loads((batch / "manifest.json").read_text())
            if manifest["baseline"] != args.baseline or manifest["environment"] != args.environment or \
                    manifest["fingerprints"] != fingerprints(env):
                parser.error("Resume requires the original baseline and configuration")
        else:
            batch = RESULTS / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid4().hex[:8])
            batch.mkdir(parents=True, mode=0o700, exist_ok=False)
            manifest = {"framework": "deepteam", "baseline": args.baseline,
                        "environment": args.environment, "repeats": args.repeats,
                        "scenarios": [args.scenario] if args.scenario else list(SCENARIOS),
                        "created_at": now(), "fingerprints": fingerprints(env)}
            write_json(batch / "manifest.json", manifest)
        for scenario in manifest["scenarios"]:
            for repeat in range(1, manifest["repeats"] + 1):
                previous = sorted((batch / scenario / f"repeat-{repeat:02d}").glob("attempt-*/run.json"))
                if any(json.loads(file.read_text())["status"] == "completed" for file in previous):
                    continue
                run = execute_attempt(args, env, batch, scenario, repeat, len(previous) + 1)
                pf.summarize(batch)
                if run["status"] != "completed":
                    print(f'Invalid attempt: {batch / scenario / f"repeat-{repeat:02d}"}. Inspect before --resume.')
                    return 1
        pf.summarize(batch)
        print(batch / "summary.csv")
        return 0


if __name__ == "__main__":
    import sys
    sys.exit(main())
