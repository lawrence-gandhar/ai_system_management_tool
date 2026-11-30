from voice_plugin_sdk import PluginDeps, PluginInstance

from voice_tts.api import build_router
from voice_tts.engine import TTSEngine
from voice_tts.settings import TTSSettings


def create_plugin(deps: PluginDeps) -> PluginInstance:
    settings = TTSSettings()
    engine = TTSEngine(settings)
    return PluginInstance(
        routers=[("/api/v1/tts", build_router(engine, settings, deps.context("tts")))], service="tts", runtime=engine
    )
