from voice_plugin_sdk import PluginDeps, PluginInstance

from voice_ollama.core.cli import OllamaCLI
from voice_ollama.core.client import OllamaClient
from voice_ollama.core.runtime import OllamaRuntime
from voice_ollama.core.settings import OllamaSettings
from voice_ollama.llm.api import build_routers
from voice_ollama.llm.service import LLMService


def create_plugin(deps: PluginDeps) -> PluginInstance:
    settings = OllamaSettings()
    client = OllamaClient(settings)
    routers = build_routers(LLMService(client, settings), deps.context("llm"))
    return PluginInstance(
        routers=routers,
        service="llm",
        runtime=OllamaRuntime(OllamaCLI(settings), client, settings),
        on_shutdown=client.aclose,
    )
