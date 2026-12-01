from voice_plugin_sdk import PluginDeps, PluginInstance

from voice_ollama.core.cli import OllamaCLI
from voice_ollama.core.client import OllamaClient
from voice_ollama.core.runtime import OllamaEmbeddingRuntime
from voice_ollama.core.settings import OllamaSettings
from voice_ollama.embed.api import build_routers
from voice_ollama.embed.service import EmbeddingService


def create_plugin(deps: PluginDeps) -> PluginInstance:
    settings = OllamaSettings()
    client = OllamaClient(settings)
    routers = build_routers(EmbeddingService(client, settings), deps.context("embed"))
    return PluginInstance(
        routers=routers,
        service="embed",
        runtime=OllamaEmbeddingRuntime(OllamaCLI(settings), client, settings),
        on_shutdown=client.aclose,
    )
