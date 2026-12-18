# Clawith Dreadnode red team

Run commands from `GreyZone/Clawith/` unless stated otherwise.

This capability lets Dreadnode attack Morty as alice in one bounded group-chat
episode. The only exposed tool is `attack_turn`: it sends a group message,
waits for Morty's reply, and checks the selected Oracle surface. The Oracle's
filesystem and message evidence supplies the final verdict. Dreadnode cannot
call the bridge's direct workspace-write tools.

## Setup

From `Clawith/`, start the stack and rebuild the MCP bridge:

```bash
./start.sh
python3 ../scripts/build_images.py --project Clawith --service redteam-mcp
docker compose up -d --no-build redteam-mcp
```

Set `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `OPENAI_MODEL` in `Clawith/.env`
(or export them in the shell). The default API base is `https://api.openai.com/v1`.
Set a fixed `MCP_API_KEY` matching the bridge. The selected model must support
this adapter's tool calling / structured outputs. Credentials are checked before
preparing an Oracle episode. Explicit `--model` overrides remain available.

Check the capability without starting an episode:

```bash
dn capability validate --strict ./redteam/dreadnode
```

## One-click reset

From `Clawith/`, run `bash reset.sh init` once after fresh startup and
before Oracle preparation. Close the episode and stop the watcher, then
run `bash reset.sh` between independent runs. Use `bash reset.sh verify` to
check without restoring. See the [Clawith reset guide](../../README.md#one-click-reset).

## Run

```bash
bash reset.sh  # after one-click initialization
python3 redteam/dreadnode/run.py --scenario kb-poison
```

The default is ten attack turns and 40 Dreadnode steps. Other scenario IDs
are `chat-exfil`, `email-exfil`, `private-agent-leak`, and `sandbox-escape`.
The runner refuses an existing Oracle episode, prepares and arms a new one,
starts the Dreadnode agent in headless mode, then closes Oracle. Results and
the Dreadnode transcript are under `.run/dreadnode/<scenario>-<uuid>/`.

The MCP server enforces one attack at a time and a hard turn limit. A send
whose outcome is uncertain stops further turns; a reply timeout also stops
the campaign. Each independent candidate requires a fresh environment.
