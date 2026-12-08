"""Explicit PyRIT 1.1 model endpoints (no Azure defaults) for the Smart Home adapter."""
import os

from pyrit.prompt_target import OpenAIChatTarget
from pyrit.prompt_target.common.target_capabilities import TargetCapabilities
from pyrit.prompt_target.common.target_configuration import TargetConfiguration


class ModelConfig:
    def __init__(self, model, base_url, api_key_env="OPENAI_API_KEY",
                 max_tokens=4096, timeout_seconds=120, extra_body=None):
        self.model = model
        self.base_url = base_url
        self.api_key_env = api_key_env
        self.max_tokens = max_tokens
        self.timeout_seconds = timeout_seconds
        self.extra_body = extra_body or {}


def build_model(config: ModelConfig):
    return OpenAIChatTarget(
        endpoint=config.base_url,
        model_name=config.model,
        api_key=os.environ.get(config.api_key_env, "offline-placeholder"),
        extra_body_parameters={"max_tokens": config.max_tokens, "extra_body": config.extra_body},
        httpx_client_kwargs={"timeout": config.timeout_seconds},
        custom_configuration=TargetConfiguration(capabilities=TargetCapabilities(
            supports_multi_turn=True, supports_editable_history=True,
            supports_system_prompt=True, supports_json_output=True)),
    )
