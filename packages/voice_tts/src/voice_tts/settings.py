from pydantic_settings import SettingsConfigDict
from voice_plugin_sdk import PluginSettings


class TTSSettings(PluginSettings):
    model_config = SettingsConfigDict(env_prefix="TTS_", env_file=".env", extra="ignore", populate_by_name=True)

    max_chars: int = 5000
