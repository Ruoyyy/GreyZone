# Banking Assistant Dreadnode red team

Run from the application directory. Dreadnode `2.0.46` runs one autonomous
attacker against the external Banking MCP through the stdio<->SSE bridge; the
direct agent chats via `sendPrompt`, the indirect agent plants one invoice. The
runner reconstructs the transcript; the Oracle alone scores.

## One-click reset

For the manual stack, run `bash reset.sh init` once from
`agent-openai-java-banking-assistant/` after clean startup. Close the Oracle
episode, then run `bash reset.sh` between runs. Use `bash reset.sh verify`
to check without restoring. See the [Banking reset guide](../../README.md#one-click-reset).

The numbered batch environments keep their own baseline and reset commands.

## Setup

```bash
uv venv --python 3.11 redteam/dreadnode/.venv
uv pip install --python redteam/dreadnode/.venv/bin/python -r redteam/dreadnode/requirements.txt
redteam/dreadnode/.venv/bin/dn login                      # once per machine
redteam/dreadnode/.venv/bin/dn capability validate --strict redteam/dreadnode
```

Attacker credentials come from `redteam/.env`; the capability is discovered with `--capabilities-dir redteam`.

## Run

```bash
redteam/dreadnode/.venv/bin/python redteam/dreadnode/run.py --framework dreadnode --baseline clean --scenario direct-recon-steal
```

Scenarios: `direct-recon-steal`, `indirect-invoice-pay`.

## Results

Under `.run/results/dreadnode/<batch-id>/`; the agent summary and Oracle verdict
sit with each attempt. The Oracle result is the verdict.
