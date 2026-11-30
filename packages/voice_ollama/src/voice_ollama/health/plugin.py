from voice_plugin_sdk import PluginDeps, PluginInstance

from voice_ollama.core.cli import OllamaCLI
from voice_ollama.core.client import OllamaClient
from voice_ollama.core.settings import OllamaSettings
from voice_ollama.health.api import build_router


def create_plugin(deps: PluginDeps) -> PluginInstance:
    settings = OllamaSettings()
    client = OllamaClient(settings)
    router = build_router(settings, OllamaCLI(settings), client, deps.admin)
    return PluginInstance(routers=[("/api/v1/ollama", router)], on_shutdown=client.aclose)
