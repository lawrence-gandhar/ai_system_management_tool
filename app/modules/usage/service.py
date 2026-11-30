import logging
import uuid
from datetime import date

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import ApiError, Usage

from app.core.types import utcnow
from app.db.models import Quota, RequestLog, UsageCounter
from app.modules.usage.schemas import QuotaStatus

log = logging.getLogger(__name__)


def current_period() -> date:
    return utcnow().date().replace(day=1)


async def quota_status(session: AsyncSession, user_id: uuid.UUID) -> list[QuotaStatus]:
    quotas = (await session.scalars(select(Quota).where(Quota.user_id == user_id).order_by(Quota.service))).all()
    counters = {
        c.service: c
        for c in await session.scalars(
            select(UsageCounter).where(UsageCounter.user_id == user_id, UsageCounter.period_start == current_period())
        )
    }
    result = []
    for quota in quotas:
        used = getattr(counters.get(quota.service), quota.unit, 0) or 0
        result.append(
            QuotaStatus(
                service=quota.service,
                unit=quota.unit,
                monthly_limit=quota.monthly_limit,
                used=used,
                remaining=max(0, quota.monthly_limit - used),
            )
        )
    return result


async def enforce_quota(session: AsyncSession, user_id: uuid.UUID, service: str) -> None:
    quota = await session.get(Quota, (user_id, service))
    if quota is None:
        return
    counter = await session.get(UsageCounter, (user_id, service, current_period()))
    if counter is not None and (getattr(counter, quota.unit) or 0) >= quota.monthly_limit:
        raise ApiError(429, "quota_exceeded", f"monthly {quota.unit} quota exceeded for {service}")


async def _increment_counters(session: AsyncSession, user_id: uuid.UUID, service: str, usage: Usage) -> None:
    insert = pg_insert if session.get_bind().dialect.name == "postgresql" else sqlite_insert
    values = {
        "requests": 1,
        "tokens": usage.prompt_tokens + usage.completion_tokens,
        "characters": usage.characters,
        "audio_seconds": usage.audio_seconds,
    }
    stmt = insert(UsageCounter).values(user_id=user_id, service=service, period_start=current_period(), **values)
    stmt = stmt.on_conflict_do_update(
        index_elements=["user_id", "service", "period_start"],
        set_={column: getattr(UsageCounter, column) + stmt.excluded[column] for column in values},
    )
    await session.execute(stmt)


async def record_request(session: AsyncSession, entry: RequestLog, usage: Usage | None) -> None:
    session.add(entry)
    if usage is not None and entry.user_id is not None:
        await _increment_counters(session, entry.user_id, entry.service, usage)
    await session.commit()
