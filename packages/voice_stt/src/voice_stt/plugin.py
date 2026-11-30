from voice_plugin_sdk import PluginDeps, PluginInstance

from voice_stt.api import build_router
from voice_stt.engine import STTEngine
from voice_stt.settings import STTSettings


def create_plugin(deps: PluginDeps) -> PluginInstance:
    settings = STTSettings()
    engine = STTEngine(settings)
    return PluginInstance(
        routers=[("/api/v1/stt", build_router(engine, settings, deps.context("stt")))], service="stt", runtime=engine
    )
