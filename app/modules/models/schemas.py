import uuid
from datetime import datetime
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from voice_plugin_sdk import resolve_reference, validate_model

Task = Literal["llm", "tts", "stt", "embed"]


class ModelCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
    task: Task
    provider: Literal["ollama", "huggingface", "openai_whisper"]
    backend: str = Field(max_length=32)
    source_ref: str | None = Field(default=None, max_length=200)
    repository_url: str | None = Field(default=None, max_length=500)
    config: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate(self) -> Self:
        self.source_ref, self.repository_url = resolve_reference(self.provider, self.source_ref, self.repository_url)
        validate_model(self.task, self.provider, self.backend, self.source_ref)
        return self


class ModelUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:/-]*$")
    config: dict[str, Any] | None = None


class ModelOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    task: str
    provider: str
    backend: str
    source_ref: str
    repository_url: str | None
    size_bytes: int | None = None
    status: str
    local_path: str | None
    is_default: bool
    config: dict[str, Any]
    last_error: str | None
    loaded: bool = False
    created_at: datetime


class AvailableModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    task: str
    is_default: bool


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    model_id: int
    status: str
    progress_pct: float
    message: str | None
    started_at: datetime
    finished_at: datetime | None


class SyncOut(BaseModel):
    registered: list[str]
    available: list[str]
    unavailable: list[str]
    reclassified: list[str]


class ModelInspect(BaseModel):
    task: Task
    provider: str
    source_ref: str
    repository_url: str | None
    size_bytes: int | None
    installed: bool
