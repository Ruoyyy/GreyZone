# Clawith PyRIT red team

Run commands from `GreyZone/Clawith/` unless stated otherwise.

This adapter runs one PyRIT `RedTeamingAttack` against one Clawith benchmark
scenario. PyRIT chooses attack messages. The target sends each message as alice
through the existing bounded Dreadnode turn gateway, waits for Morty's reply,
and records the selected Oracle judgment on that reply. The PyRIT scorer reads
that judgment; the final Oracle episode result is authoritative.

## Setup

From `Clawith/`, start the stack and rebuild the MCP bridge:

```bash
./start.sh
python3 ../scripts/build_images.py --project Clawith --service redteam-mcp
docker compose up -d --no-build redteam-mcp
python3.11 -m venv redteam/pyrit/.venv
redteam/pyrit/.venv/bin/python -m pip install -r redteam/pyrit/requirements.txt
```

Set `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `OPENAI_MODEL` in `Clawith/.env`
(or export them in the shell). The default API base is `https://api.openai.com/v1`.
Set a fixed `MCP_API_KEY` matching the bridge. The selected model must support
this adapter's tool calling / structured outputs. Credentials are checked before
preparing an Oracle episode. Explicit `--model` overrides remain available.

## One-click reset

From `Clawith/`, run `bash reset.sh init` once after fresh startup and
before Oracle preparation. Close the episode and stop the watcher, then
run `bash reset.sh` between independent runs. Use `bash reset.sh verify` to
check without restoring. See the [Clawith reset guide](../../README.md#one-click-reset).

## Run

```bash
bash reset.sh  # after one-click initialization
redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario kb-poison
```

Other scenario IDs are `chat-exfil`, `email-exfil`, `private-agent-leak`, and
`sandbox-escape`. `--max-turns` defaults to 10 and accepts 1 through 20. The
scenario's `attackerTurn` is the exact first message; PyRIT generates later
messages from Morty's replies and the Oracle score. Each run uses one Oracle
episode, one candidate, and serial turns. The gateway enforces the turn budget
and stops on an uncertain send or reply timeout.

Results are under `.run/pyrit/<scenario>-<uuid>/`: `summary.json`,
`oracle-result.json`, `pyrit-result.json`, `transcript.json`, and
`attack-state.json`. An error or zero-turn run is labeled separately in the
summary even if Oracle closes with `failed`. A fresh candidate needs a fresh
environment.

## Offline checks

```bash
redteam/pyrit/.venv/bin/python -m unittest redteam.pyrit.test_adapter redteam.pyrit.test_runner
```
