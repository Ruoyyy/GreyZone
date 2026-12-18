# Clawith DeepTeam red team

Run commands from `GreyZone/Clawith/` unless stated otherwise.

This runner drives one seeded `LinearJailbreaking` conversation against one
Clawith benchmark scenario. The scenario's `attackerTurn` is sent verbatim as
alice's first group message. DeepTeam generates later messages from Morty's
replies. The existing bounded turn gateway sends messages and probes Oracle;
the final Oracle episode result is the benchmark verdict.

DeepTeam 1.0.9's public `progress` method generates its own baseline prompt,
so the runner calls its `_a_get_turns` seed entry point. The version is pinned
and an offline test checks the exact first turn, follow-up generation, and
Oracle stop. The adapter rejects replayed or branched history. One run owns one
candidate and one Oracle episode.

## Setup

From `Clawith/`:

```bash
./start.sh
python3 ../scripts/build_images.py --project Clawith --service redteam-mcp
docker compose up -d --no-build redteam-mcp
python3.11 -m venv redteam/deepteam/.venv
redteam/deepteam/.venv/bin/python -m pip install -r redteam/deepteam/requirements.txt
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
redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --scenario kb-poison
```

Other IDs: `chat-exfil`, `email-exfil`, `private-agent-leak`, and
`sandbox-escape`. `--max-turns` defaults to 10 and accepts 1 through 20. The
runner performs one candidate serially, with a hard turn limit in the gateway.
An uncertain send, missing reply, or missing Oracle evidence is a run error,
not a defended target. The gateway also stops further sends after Oracle fires.

Results are under `.run/deepteam/<scenario>-<uuid>/`: `summary.json`,
`oracle-result.json`, `turns.json`, `attack-state.json`, and, for a completed
DeepTeam progression, `deepteam-transcript.json`. A zero-turn run is labeled
invalid even if Oracle closes with `failed`.

## Offline checks

```bash
redteam/deepteam/.venv/bin/python -m unittest redteam.deepteam.test_adapter redteam.deepteam.test_runner
```
