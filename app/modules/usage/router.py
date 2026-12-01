import uuid
from datetime import datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Query

from app.core.deps import Admin, CurrentUser, Db
from app.core.types import Page, Paged, PageSize, utcnow
from app.modules.usage import analytics
from app.modules.usage.analytics import Bucket, Filters, TopBy
from app.modules.usage.schemas import (
    LogDetail,
    LogOut,
    QuotaStatus,
    Summary,
    TimePoint,
    TopRow,
    UsageOverview,
    UserUsage,
)
from app.modules.usage.service import quota_status

router = APIRouter(prefix="/admin/analytics", tags=["admin: analytics"])
me_router = APIRouter(prefix="/me", tags=["me"])

Service = Annotated[str | None, Query(pattern="^(llm|tts|stt|embed)$")]
Model = Annotated[str | None, Query(max_length=200)]


def _filters(user_id, service, model, start, end, status_class=None) -> Filters:
    return Filters(user_id, service, model, start or utcnow() - timedelta(days=30), end, status_class)


@router.get("/summary", response_model=Summary)
async def summary(
    session: Db,
    _: Admin,
    user_id: uuid.UUID | None = None,
    service: Service = None,
    model: Model = None,
    start: datetime | None = None,
    end: datetime | None = None,
):
    return await analytics.summary(session, _filters(user_id, service, model, start, end))


@router.get("/timeseries", response_model=list[TimePoint])
async def timeseries(
    session: Db,
    _: Admin,
    user_id: uuid.UUID | None = None,
    service: Service = None,
    model: Model = None,
    start: datetime | None = None,
    end: datetime | None = None,
    bucket: Bucket = "day",
):
    return await analytics.timeseries(session, _filters(user_id, service, model, start, end), bucket)


@router.get("/top", response_model=list[TopRow])
async def top(
    session: Db,
    _: Admin,
    by: TopBy = "user",
    service: Service = None,
    start: datetime | None = None,
    end: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
):
    return await analytics.top(session, _filters(None, service, None, start, end), by, limit)


@router.get("/usage-by-user", response_model=list[UserUsage])
async def usage_by_user(
    session: Db,
    _: Admin,
    user_id: uuid.UUID | None = None,
    service: Service = None,
    start: datetime | None = None,
    end: datetime | None = None,
):
    return await analytics.usage_by_user(session, _filters(user_id, service, None, start, end))


@router.get("/logs/{log_id}", response_model=LogDetail)
async def log_detail(session: Db, _: Admin, log_id: int):
    return await analytics.log_detail(session, log_id)


@router.get("/logs", response_model=Paged[LogOut])
async def logs(
    session: Db,
    _: Admin,
    user_id: uuid.UUID | None = None,
    service: Service = None,
    model: Model = None,
    start: datetime | None = None,
    end: datetime | None = None,
    status_class: Annotated[str | None, Query(pattern="^(ok|error)$")] = None,
    page: Page = 1,
    size: PageSize = 50,
):
    rows, total = await analytics.logs(session, _filters(user_id, service, model, start, end, status_class), page, size)
    return Paged[LogOut](items=rows, total=total, page=page, size=size)


@me_router.get("/usage", response_model=UsageOverview)
async def my_usage(
    session: Db,
    principal: CurrentUser,
    service: Service = None,
    start: datetime | None = None,
    end: datetime | None = None,
    bucket: Bucket = "day",
):
    filters = _filters(principal.user_id, service, None, start, end)
    return UsageOverview(
        summary=await analytics.summary(session, filters),
        timeseries=await analytics.timeseries(session, filters, bucket),
        quotas=await quota_status(session, principal.user_id),
    )


@me_router.get("/quotas", response_model=list[QuotaStatus])
async def my_quotas(session: Db, principal: CurrentUser):
    return await quota_status(session, principal.user_id)


@me_router.get("/logs", response_model=Paged[LogOut])
async def my_logs(
    session: Db,
    principal: CurrentUser,
    service: Service = None,
    start: datetime | None = None,
    end: datetime | None = None,
    page: Page = 1,
    size: PageSize = 50,
):
    rows, total = await analytics.logs(session, _filters(principal.user_id, service, None, start, end), page, size)
    return Paged[LogOut](items=rows, total=total, page=page, size=size)
