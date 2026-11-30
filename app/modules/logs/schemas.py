from typing import Any

from pydantic import BaseModel, ConfigDict

from app.logstore.sections import Kind, Level, Section


class LogRow(BaseModel):
    id: str
    ts: str
    section: Section
    kind: Kind
    level: Level
    message: str
    truncated: bool
    action: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    actor_id: str | None = None
    ip: str | None = None
    request_id: str | None = None
    source: str | None = None
    method: str | None = None
    path: str | None = None
    status: int | None = None
    duration_ms: float | None = None
    logger: str | None = None


class CursorPage[T](BaseModel):
    model_config = ConfigDict(from_attributes=True)

    items: list[T]
    next_cursor: str | None
    tail_cursor: str | None
    partial: bool
    searched_to: str | None
    skipped: int


class LogHealth(BaseModel):
    healthy: bool
    failures: int
    dropped: int
    pending: int
    last_error: str | None


class LogOverview(BaseModel):
    sections: list[Section]
    kinds: list[Kind]
    levels: list[Level]
    health: LogHealth


LogEntry = dict[str, Any]
