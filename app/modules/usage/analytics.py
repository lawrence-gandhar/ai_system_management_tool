import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from sqlalchemy import Select, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer
from voice_plugin_sdk import ApiError

from app.core.types import as_utc
from app.db.models import ApiKey, RequestLog, User
from app.modules.usage.schemas import LogDetail, LogOut, ModelAdoption, Summary, TimePoint, TopRow, UserUsage

Bucket = Literal["hour", "day"]
TopBy = Literal["user", "model", "service"]


@dataclass(frozen=True)
class Filters:
    user_id: uuid.UUID | None = None
    service: str | None = None
    model_name: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    status_class: Literal["ok", "error"] | None = None

    def apply(self, stmt: Select) -> Select:
        conditions = [
            (RequestLog.user_id == self.user_id) if self.user_id else None,
            (RequestLog.service == self.service) if self.service else None,
            (RequestLog.model_name == self.model_name) if self.model_name else None,
            (RequestLog.ts >= self.start) if self.start else None,
            (RequestLog.ts <= self.end) if self.end else None,
            (RequestLog.status_code < 400) if self.status_class == "ok" else None,
            (RequestLog.status_code >= 400) if self.status_class == "error" else None,
        ]
        return stmt.where(*[c for c in conditions if c is not None])


def _sum(column):
    return func.coalesce(func.sum(column), 0)


_ERRORS = _sum(case((RequestLog.status_code >= 400, 1), else_=0))
_TOKENS = _sum(RequestLog.prompt_tokens + RequestLog.completion_tokens)
_USER_LABEL = func.coalesce(User.email, "(deleted)")


def _join_user(stmt: Select) -> Select:
    return stmt.join(User, User.id == RequestLog.user_id, isouter=True)


def _bucket_expr(session: AsyncSession, bucket: Bucket):
    if session.get_bind().dialect.name == "postgresql":
        return func.date_trunc(bucket, RequestLog.ts)
    return func.strftime("%Y-%m-%dT%H:00:00" if bucket == "hour" else "%Y-%m-%dT00:00:00", RequestLog.ts)


async def summary(session: AsyncSession, filters: Filters) -> Summary:
    row = (
        await session.execute(
            filters.apply(
                select(
                    func.count(RequestLog.id),
                    _ERRORS,
                    func.coalesce(func.avg(RequestLog.latency_ms), 0),
                    _sum(RequestLog.prompt_tokens),
                    _sum(RequestLog.completion_tokens),
                    _sum(RequestLog.characters),
                    _sum(RequestLog.audio_seconds),
                )
            )
        )
    ).one()
    return Summary(
        requests=row[0],
        errors=int(row[1]),
        avg_latency_ms=round(float(row[2]), 1),
        prompt_tokens=int(row[3]),
        completion_tokens=int(row[4]),
        characters=int(row[5]),
        audio_seconds=round(float(row[6]), 2),
    )


async def timeseries(session: AsyncSession, filters: Filters, bucket: Bucket) -> list[TimePoint]:
    bucket_col = _bucket_expr(session, bucket)
    rows = await session.execute(
        filters.apply(
            select(
                bucket_col,
                func.count(RequestLog.id),
                _ERRORS,
                _TOKENS,
                _sum(RequestLog.characters),
                _sum(RequestLog.audio_seconds),
            )
        )
        .group_by(bucket_col)
        .order_by(bucket_col)
    )
    return [
        TimePoint(
            bucket=b.isoformat() if hasattr(b, "isoformat") else str(b),
            requests=n,
            errors=int(e),
            tokens=int(t),
            characters=int(c),
            audio_seconds=round(float(a), 2),
        )
        for b, n, e, t, c, a in rows
    ]


async def top(session: AsyncSession, filters: Filters, by: TopBy, limit: int) -> list[TopRow]:
    aggregates = (func.count(RequestLog.id), _TOKENS, _sum(RequestLog.characters), _sum(RequestLog.audio_seconds))
    if by == "user":
        stmt = _join_user(select(RequestLog.user_id, _USER_LABEL, *aggregates)).group_by(RequestLog.user_id, User.email)
    else:
        column = RequestLog.model_name if by == "model" else RequestLog.service
        stmt = select(column, func.coalesce(column, "(none)"), *aggregates).group_by(column)
    rows = await session.execute(filters.apply(stmt).order_by(func.count(RequestLog.id).desc()).limit(limit))
    return [
        TopRow(
            key=str(k), label=str(label), requests=n, tokens=int(t), characters=int(c), audio_seconds=round(float(a), 2)
        )
        for k, label, n, t, c, a in rows
    ]


def _with_actor(stmt: Select) -> Select:
    stmt = _join_user(stmt.add_columns(User.email, ApiKey.name))
    return stmt.join(ApiKey, ApiKey.id == RequestLog.api_key_id, isouter=True)


def _log_out[T: LogOut](schema: type[T], entry: RequestLog, email: str | None, key_name: str | None) -> T:
    return schema.model_validate(entry).model_copy(update={"user_email": email, "api_key_name": key_name})


async def logs(session: AsyncSession, filters: Filters, page: int, size: int) -> tuple[list[LogOut], int]:
    stmt = filters.apply(select(RequestLog))
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await session.execute(
        _with_actor(stmt).order_by(RequestLog.ts.desc(), RequestLog.id.desc()).offset((page - 1) * size).limit(size)
    )
    return [_log_out(LogOut, *row) for row in rows], total or 0


async def log_detail(session: AsyncSession, log_id: int) -> LogDetail:
    stmt = select(RequestLog).options(undefer(RequestLog.input_text), undefer(RequestLog.output_text))
    row = (await session.execute(_with_actor(stmt.where(RequestLog.id == log_id)))).first()
    if row is None:
        raise ApiError(404, "log_entry_not_found", "log entry not found")
    return _log_out(LogDetail, *row)


async def usage_by_user(session: AsyncSession, filters: Filters) -> list[UserUsage]:
    """Time spent and activity window per user and service, longest first."""
    total_ms = _sum(RequestLog.latency_ms)
    stmt = _join_user(
        select(
            RequestLog.user_id,
            _USER_LABEL,
            RequestLog.service,
            func.count(RequestLog.id),
            _ERRORS,
            total_ms,
            func.min(RequestLog.ts),
            func.max(RequestLog.ts),
        )
    ).group_by(RequestLog.user_id, User.email, RequestLog.service)
    rows = await session.execute(filters.apply(stmt).order_by(total_ms.desc(), _USER_LABEL, RequestLog.service))
    return [
        UserUsage(
            user_id=user_id,
            user_email=email,
            service=service,
            requests=requests,
            errors=int(errors),
            total_ms=int(total),
            first_used=as_utc(first),
            last_used=as_utc(last),
        )
        for user_id, email, service, requests, errors, total, first, last in rows
    ]


async def model_adoption(session: AsyncSession, filters: Filters) -> list[ModelAdoption]:
    rows = await session.execute(
        filters.apply(
            select(
                RequestLog.model_name,
                RequestLog.service,
                func.count(func.distinct(RequestLog.user_id)),
                func.count(RequestLog.id),
                _TOKENS,
                _ERRORS,
            ).where(RequestLog.model_name.is_not(None))
        )
        .group_by(RequestLog.model_name, RequestLog.service)
        .order_by(func.count(func.distinct(RequestLog.user_id)).desc(), func.count(RequestLog.id).desc())
    )
    return [
        ModelAdoption(model_name=r[0], service=r[1], users=r[2], requests=r[3], tokens=int(r[4]), errors=int(r[5]))
        for r in rows
    ]


async def active_users(session: AsyncSession, filters: Filters) -> int:
    return (await session.scalar(filters.apply(select(func.count(func.distinct(RequestLog.user_id)))))) or 0
