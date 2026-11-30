from pydantic_settings import BaseSettings, SettingsConfigDict


class OllamaSettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OLLAMA_", env_file=".env", extra="ignore")

    host: str = "127.0.0.1:11434"
    bin: str = "ollama"
    cmd_timeout_s: float = 30
    pull_timeout_s: float = 7200
    request_timeout_s: float = 300
    keep_alive: str = "30m"
    registry_url: str = "https://registry.ollama.ai"

    @property
    def base_url(self) -> str:
        return self.host if "://" in self.host else f"http://{self.host}"
