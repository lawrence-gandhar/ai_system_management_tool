import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict


class QuotaStatus(BaseModel):
    service: str
    unit: str
    monthly_limit: int
    used: float
    remaining: float


class Summary(BaseModel):
    requests: int
    errors: int
    avg_latency_ms: float
    prompt_tokens: int
    completion_tokens: int
    characters: int
    audio_seconds: float


class TimePoint(BaseModel):
    bucket: str
    requests: int
    errors: int
    tokens: int
    characters: int
    audio_seconds: float


class TopRow(BaseModel):
    key: str
    label: str
    requests: int
    tokens: int
    characters: int
    audio_seconds: float


class UsageOverview(BaseModel):
    summary: Summary
    timeseries: list[TimePoint]
    quotas: list[QuotaStatus]


class LogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ts: datetime
    request_id: str
    user_id: uuid.UUID | None
    user_email: str | None = None
    api_key_id: uuid.UUID | None
    api_key_name: str | None = None
    auth_type: str
    service: str
    endpoint: str
    model_name: str | None
    status_code: int
    error_code: str | None
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    characters: int
    audio_seconds: float
    client_ip: str | None


class LogDetail(LogOut):
    user_agent: str | None
    input_text: str | None
    output_text: str | None


class UserUsage(BaseModel):
    user_id: uuid.UUID | None
    user_email: str
    service: str
    requests: int
    errors: int
    total_ms: int
    first_used: datetime
    last_used: datetime


class ModelAdoption(BaseModel):
    model_name: str
    service: str
    users: int
    requests: int
    tokens: int
    errors: int
