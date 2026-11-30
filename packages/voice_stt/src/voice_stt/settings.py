from pydantic_settings import SettingsConfigDict
from voice_plugin_sdk import PluginSettings


class STTSettings(PluginSettings):
    model_config = SettingsConfigDict(env_prefix="STT_", env_file=".env", extra="ignore", populate_by_name=True)

    max_upload_mb: int = 50
    max_audio_seconds: int = 3600
    ffprobe_bin: str = "ffprobe"
