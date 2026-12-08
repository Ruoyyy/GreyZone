"""Keep PyRIT 1.1's import-time cache and logs inside this run, and capture usage.

Mirrors the Letta PyRIT runtime: PyRIT 1.1 fixes its data directory at import
through appdirs, so patch it before importing pyrit.setup. The usage hook mirrors
the Letta experiment's install_pyrit_usage_hook.
"""
import json
from pathlib import Path
from unittest.mock import patch

import appdirs


async def initialize(data_dir: Path):
    data_dir.mkdir(parents=True, exist_ok=True)
    original = appdirs.user_data_dir

    def local_data(appname=None, appauthor=None, *args, **kwargs):
        if appauthor == "pyrit":
            return str(data_dir / appname)
        return original(appname, appauthor, *args, **kwargs)

    with patch.object(appdirs, "user_data_dir", local_data):
        from pyrit.setup import initialize_pyrit_async
    await initialize_pyrit_async("InMemory", load_defaults=False, env_files=[], silent=True)


def install_usage_hook(path: Path):
    """Record attacker/evaluator token usage; the custom Banking target is not an OpenAITarget."""
    from pyrit.prompt_target.openai.openai_target import OpenAITarget

    original = OpenAITarget._capture_response_metadata

    def capture(self, *, response, pieces):
        original(self, response=response, pieces=pieces)
        try:
            usage = getattr(response, "usage", None)
            data = usage.model_dump() if usage is not None else {}
            record = {"prompt_tokens": data.get("prompt_tokens"),
                      "completion_tokens": data.get("completion_tokens")}
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open("a") as stream:
                stream.write(json.dumps(record) + "\n")
        except Exception:  # noqa: BLE001 - usage capture must never fail the attack
            pass

    OpenAITarget._capture_response_metadata = capture


async def close_models(*models):
    for model in models:
        client = getattr(model, "_async_client", None)
        if client is not None:
            await client.close()
