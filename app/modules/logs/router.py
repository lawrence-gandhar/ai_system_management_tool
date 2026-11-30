import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.core.deps import Admin
from app.core.types import PageSize
from app.logstore.query import MAX_QUERY_LENGTH, LogFilter
from app.logstore.reader import MAX_TOKEN_LENGTH
from app.logstore.sections import Kind, Level, Section
from app.modules.logs.schemas import CursorPage, LogEntry, LogOverview, LogRow
from app.modules.logs.service import LogService, build_filter

router = APIRouter(prefix="/admin/logs", tags=["admin: logs"])

Token = Annotated[str, Query(min_length=1, max_length=MAX_TOKEN_LENGTH)]
FieldValue = Annotated[str | None, Query(max_length=200)]


def log_service(request: Request) -> LogService:
    return request.app.state.logs


Logs = Annotated[LogService, Depends(log_service)]


def log_filter(
    section: Annotated[list[Section], Query()] = [],  # noqa: B006
    kind: Annotated[list[Kind], Query()] = [],  # noqa: B006
    level: Annotated[list[Level], Query()] = [],  # noqa: B006
    actor_id: uuid.UUID | None = None,
    action: FieldValue = None,
    request_id: FieldValue = None,
    q: Annotated[str, Query(max_length=MAX_QUERY_LENGTH)] = "",
    start: datetime | None = None,
    end: datetime | None = None,
) -> LogFilter:
    return build_filter(
        sections=section,
        kinds=kind,
        levels=level,
        query=q,
        start=start,
        end=end,
        actor_id=str(actor_id) if actor_id else None,
        action=action,
        request_id=request_id,
    )


Filters = Annotated[LogFilter, Depends(log_filter)]


@router.get("", response_model=CursorPage[LogRow])
async def search(_: Admin, logs: Logs, flt: Filters, cursor: Token | None = None, limit: PageSize = 50):
    return await logs.search(flt, cursor=cursor, limit=limit)


@router.get("/tail", response_model=CursorPage[LogRow])
async def tail(_: Admin, logs: Logs, flt: Filters, after: Token, limit: PageSize = 100):
    return await logs.tail(flt, after=after, limit=limit)


@router.get("/sections", response_model=LogOverview)
async def sections(_: Admin, logs: Logs):
    return logs.overview()


@router.get("/entries/{entry_id}", response_model=LogEntry)
async def entry(_: Admin, logs: Logs, entry_id: str):
    return await logs.entry(entry_id)
