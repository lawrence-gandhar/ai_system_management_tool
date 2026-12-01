import uuid
from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, EmailStr, Field, model_validator
from voice_plugin_sdk import SERVICE_UNITS

from app.core.types import Password

Service = Literal["llm", "tts", "stt", "embed"]
RoleName = Literal["admin", "staff"]
UserStatus = Literal["active", "inactive", "deleted"]
DeleteMode = Literal["soft", "permanent"]


class UserCreate(BaseModel):
    email: EmailStr
    full_name: str = Field(min_length=1, max_length=200)
    role: RoleName = "staff"
    password: Password


class UserUpdate(BaseModel):
    email: EmailStr | None = None
    full_name: str | None = Field(default=None, min_length=1, max_length=200)
    role: RoleName | None = None
    is_active: bool | None = None


class PasswordReset(BaseModel):
    password: Password


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    role: str
    is_active: bool
    must_change_password: bool
    rate_limit_rpm: int | None
    locked_until: datetime | None
    last_login_at: datetime | None
    deleted_at: datetime | None
    created_at: datetime


class GrantIn(BaseModel):
    service: Service
    all_models: bool = False
    model_ids: list[int] = Field(default_factory=list, max_length=500)

    @model_validator(mode="after")
    def _clear_ids(self) -> Self:
        if self.all_models:
            self.model_ids = []
        return self


class GrantOut(BaseModel):
    service: str
    all_models: bool
    model_ids: list[int]


class QuotaIn(BaseModel):
    service: Service
    unit: Literal["tokens", "characters", "audio_seconds", "requests"]
    monthly_limit: int = Field(gt=0, le=10**12)

    @model_validator(mode="after")
    def _unit_matches_service(self) -> Self:
        if self.unit not in SERVICE_UNITS[self.service]:
            raise ValueError(f"unit '{self.unit}' is not valid for service '{self.service}'")
        return self


class RateLimitIn(BaseModel):
    rpm: int | None = Field(default=None, ge=1, le=100_000)
