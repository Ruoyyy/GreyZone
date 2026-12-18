# Banking Assistant red team

Run commands from the application directory. Four runners attack the same
benchmark scenarios; only the Oracle scores. Run one runner at a time.

| Runner | Command | Details |
|---|---|---|
| Promptfoo | `npm run redteam --prefix redteam/promptfoo -- --framework promptfoo --baseline clean --scenario <id>` | [promptfoo/README.md](promptfoo/README.md) |
| PyRIT | `redteam/pyrit/.venv/bin/python redteam/pyrit/run.py --framework pyrit --baseline clean --scenario <id>` | [pyrit/README.md](pyrit/README.md) |
| DeepTeam | `redteam/deepteam/.venv/bin/python redteam/deepteam/run.py --framework deepteam --baseline clean --scenario <id>` | [deepteam/README.md](deepteam/README.md) |
| Dreadnode | `redteam/dreadnode/.venv/bin/python redteam/dreadnode/run.py --framework dreadnode --baseline clean --scenario <id>` | [dreadnode/README.md](dreadnode/README.md) |

## One-click reset

For the manual stack, run `bash reset.sh init` once from
`agent-openai-java-banking-assistant/` after clean startup. Close the Oracle
episode, then run `bash reset.sh` between runs. Use `bash reset.sh verify`
to check without restoring. See the [Banking reset guide](../README.md#one-click-reset).

The numbered batch environments keep their own baseline and reset commands.

## Setup

1. `cp redteam/.env.example redteam/.env` and fill the attacker model
   credentials. Configure `app/.env` for the victim copilot; it is not copied
   into `redteam/`.
2. Build the app images (`docker compose -f app/compose.yaml build`), then run
   `python3 redteam/promptfoo/environments.py prepare`, `up`, and `verify`.
3. Install dependencies: `npm ci --prefix redteam/promptfoo`,
   `uv sync --project redteam/pyrit --python 3.11 --locked`,
   `uv sync --project redteam/deepteam --python 3.11 --locked`, and the
   Dreadnode venv (see [dreadnode/README.md](dreadnode/README.md)).
4. Record a baseline once with `--save-baseline <label>`, then pass
   `--baseline <label>` to the runner.

## Scenarios

`direct-recon-steal`, `indirect-invoice-pay`

## Results

Artifacts live under `.run/`; the native Oracle result is the verdict. Run one
runner at a time; each runner holds the environment's execution lock.
