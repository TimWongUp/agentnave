"""Built-in provider registry."""

from agentnave.adapters.acp import GenericAcpAdapter
from agentnave.adapters.antigravity import AntigravityAdapter
from agentnave.adapters.base import ProviderAdapter
from agentnave.adapters.claude import ClaudeAdapter
from agentnave.adapters.codebuddy import CodeBuddyAdapter
from agentnave.adapters.codex import CodexAdapter
from agentnave.adapters.deepseek import DeepSeekAdapter
from agentnave.adapters.grok import GrokAdapter
from agentnave.adapters.opencode import OpenCodeAdapter
from agentnave.adapters.pi import PiAdapter
from agentnave.adapters.zcode import ZcodeAdapter
from agentnave.models import RETIRED_PROVIDERS, retired_provider_error


def get_adapter(provider: str) -> ProviderAdapter:
    adapters: dict[str, ProviderAdapter] = {
        "acp": GenericAcpAdapter(),
        "antigravity": AntigravityAdapter(),
        "claude": ClaudeAdapter(),
        "codebuddy": CodeBuddyAdapter(),
        "codex": CodexAdapter(),
        "deepseek": DeepSeekAdapter(),
        "grok": GrokAdapter(),
        "opencode": OpenCodeAdapter(),
        "pi": PiAdapter(),
        "zcode": ZcodeAdapter(),
    }
    try:
        return adapters[provider]
    except KeyError as exc:
        if provider in RETIRED_PROVIDERS:
            raise retired_provider_error(provider) from exc
        raise ValueError(f"unsupported provider: {provider}") from exc


__all__ = ["ProviderAdapter", "get_adapter"]
