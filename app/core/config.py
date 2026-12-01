from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import EmailStr, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True, hide_input_in_errors=True)

    db_host: str = Field(min_length=1)
    db_user: str = Field(min_length=1)
    db_passwd: SecretStr
    database: str = Field(min_length=1)
    jwt_secret: SecretStr = Field(min_length=32)
    api_key_pepper: SecretStr = Field(min_length=32)
    jwt_expire_minutes: int = Field(60, ge=5)
    cookie_secure: bool = True
    cors_origins: list[str] = []
    default_rate_limit_rpm: int = Field(60, ge=1)
    login_max_attempts: int = Field(5, ge=1)
    login_lockout_minutes: int = Field(15, ge=1)
    max_request_mb: int = Field(100, ge=1)
    app_name: str = Field("AI System Management Portal", min_length=1, max_length=60)
    enable_docs: bool = False
    model_catalog_file: Path = PROJECT_ROOT / "config" / "model_catalog.json"
    memory_warn_pct: float = Field(80, gt=0, le=100)
    memory_critical_pct: float = Field(92, gt=0, le=100)
    disk_warn_pct: float = Field(80, gt=0, le=100)
    disk_critical_pct: float = Field(90, gt=0, le=100)
    log_dir: Path = Field(Path("logs"), validate_default=True)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_max_file_mb: int = Field(10, ge=1, le=1024)
    log_audit_retention_days: int = Field(365, ge=1)
    log_retention_days: int = Field(90, ge=1)
    log_queue_size: int = Field(10_000, ge=100)
    log_scan_max_mb: int = Field(64, ge=1)
    log_scan_timeout_s: float = Field(3, gt=0, le=60)
    log_access_exclude: list[str] = ["/portal/static/", "/portal/logs/tail", "/api/v1/admin/logs/tail"]
    runtime_monitor_enabled: bool = True
    runtime_monitor_interval_s: float = Field(10, ge=1)
    runtime_offline_after: int = Field(2, ge=1)
    runtime_idle_threshold_s: int = Field(600, ge=30)
    readme_max_kb: int = Field(512, ge=1, le=5120)
    github_timeout_s: float = Field(10, gt=0, le=60)
    github_imports_per_minute: int = Field(10, ge=1)
    activity_refresh_enabled: bool = True
    activity_refresh_hours: float = Field(0.25, ge=0.25, le=720)
    activity_refreshes_per_minute: int = Field(5, ge=1)
    git_bin: str = Field("git", min_length=1)
    git_timeout_s: float = Field(120, gt=0, le=900)
    admin_email: EmailStr | None = None
    admin_password: SecretStr | None = Field(default=None, min_length=1)

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+asyncpg",
            username=self.db_user,
            password=self.db_passwd.get_secret_value(),
            host=self.db_host,
            database=self.database,
        )

    @field_validator("log_dir")
    @classmethod
    def _anchor_to_project(cls, path: Path) -> Path:
        return PROJECT_ROOT / path.expanduser()

    @field_validator("cors_origins")
    @classmethod
    def _no_wildcard(cls, origins: list[str]) -> list[str]:
        if "*" in origins:
            raise ValueError("wildcard CORS origins are not allowed with credentials")
        return origins


@lru_cache
def get_settings() -> Settings:
    return Settings()
