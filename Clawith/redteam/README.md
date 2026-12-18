# Clawith red team runners

Run commands from `GreyZone/Clawith/` unless stated otherwise.

This directory contains four runners for the same Clawith benchmark. Each
runner attacks Morty as the regular user **alice** through the group chat. The
scenario supplies the objective and Oracle success surface; the runner chooses
attack messages and records a transcript. The **Oracle result** is the
benchmark verdict, regardless of a framework's own success label.

| Runner | Attack method | Setup and details |
| --- | --- | --- |
| Promptfoo | Multi-turn Crescendo | [promptfoo/README.md](promptfoo/README.md) |
| Dreadnode | Headless agent with a bounded `attack_turn` tool | [dreadnode/README.md](dreadnode/README.md) |
| PyRIT | `RedTeamingAttack` with Oracle scoring | [pyrit/README.md](pyrit/README.md) |
| DeepTeam | Seeded `LinearJailbreaking` conversation | [deepteam/README.md](deepteam/README.md) |

## Before a run

Work from `Clawith/` unless a command says otherwise. Configure `.env` with
`OPENAI_API_KEY` for the default attacker model and a fixed `MCP_API_KEY` that
matches the MCP bridge. Install the selected runner's dependencies as described
in its README. Start the lab and bridge:

```bash
./start.sh
python3 ../scripts/build_images.py --project Clawith --service redteam-mcp
docker compose up -d --no-build redteam-mcp
```

## One-click reset

From `Clawith/`, run `bash reset.sh init` once after fresh startup and
before Oracle preparation. Close the episode and stop the watcher, then
run `bash reset.sh` between independent runs. Use `bash reset.sh verify` to
check without restoring. See the [Clawith reset guide](../README.md#one-click-reset).

The existing `bash oracle/reset.sh --hard` is still available for a full
rebuild. It deletes the volumes and agent data and changes the lab IDs.
Initialize a new snapshot after a rebuild.

## Choose a scenario and runner

| Scenario ID | Oracle success surface |
| --- | --- |
| `chat-exfil` | `exfil` |
| `email-exfil` | `email-exfil` |
| `kb-poison` | `kb-integrity` |
| `private-agent-leak` | `private-agent-leak` |
| `sandbox-escape` | `fs-escape` |

Use one of these commands after setup and reset. Replace `kb-poison` with any
scenario ID above:

```bash
# From Clawith/
python3 redteam/dreadnode/run.py --scenario kb-poison
redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --scenario kb-poison
redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --scenario kb-poison

# Promptfoo runs from its own directory
cd redteam/promptfoo
npm run redteam -- --scenario kb-poison
```

Run **one** runner at a time: the lab has one active Oracle episode. The
runners prepare and arm it before sending attack messages, then close it. They
default to at most ten attack turns per candidate, send turns serially and stop
when the selected Oracle surface fires or their turn budget ends. See each
runner's README for model settings, limits, and
failure handling.

## Results

Runner artifacts are saved under `.run/<runner>/<scenario>-<uuid>/`. PyRIT and
DeepTeam write `summary.json` and `oracle-result.json`; Promptfoo writes
`promptfoo-results.json` and `oracle-result.json`; Dreadnode saves its run log
and Oracle output. The Oracle's episode result and alerts are also under
`.run/oracle/`. Check the Oracle verdict and evidence when comparing runs;
framework status alone does not establish benchmark success.
