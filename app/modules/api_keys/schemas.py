import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.types import as_utc, utcnow


class ApiKeyCreate(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    service: Literal["llm", "tts", "stt", "embed"]
    model_ids: list[int] = Field(min_length=1, max_length=50)
    expires_at: datetime | None = None

    @field_validator("expires_at")
    @classmethod
    def _future(cls, value: datetime | None) -> datetime | None:
        if value is not None and as_utc(value) <= utcnow():
            raise ValueError("expires_at must be in the future")
        return value


class KeyModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str


class ApiKeyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    user_id: uuid.UUID
    name: str
    prefix: str
    services: list[str]
    restricted: bool
    models: list[KeyModel]
    expires_at: datetime | None
    last_used_at: datetime | None
    revoked_at: datetime | None
    created_at: datetime


class ApiKeyCreated(ApiKeyOut):
    key: str


class ApiKeyRevealed(BaseModel):
    key: str
