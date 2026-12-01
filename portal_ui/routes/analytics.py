import uuid
from datetime import timedelta
from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.core.deps import Db
from app.core.types import utcnow
from app.modules.usage import analytics
from app.modules.usage.analytics import Filters
from app.modules.users import service as users
from portal_ui.deps import PortalAdmin
from portal_ui.rendering import PortalRoute, render

router = APIRouter(prefix="/portal", route_class=PortalRoute, include_in_schema=False)

Service = Annotated[str, Query(pattern="^(|llm|tts|stt|embed)$")]
Status = Annotated[str, Query(pattern="^(|ok|error)$")]


def _filters(user_id: str, service: str, status: str, days: int) -> Filters:
    return Filters(
        user_id=uuid.UUID(user_id) if user_id else None,
        service=service or None,
        status_class=status or None,
        start=utcnow() - timedelta(days=days),
    )


@router.get("/analytics")
async def analytics_page(request: Request, session: Db, principal: PortalAdmin):
    members, _ = await users.list_users(session, query=None, role=None, status=None, page=1, size=200)
    return render(request, "analytics.html", principal=principal, users=members)


@router.get("/analytics/summary")
async def summary(
    request: Request,
    session: Db,
    _: PortalAdmin,
    user_id: str = "",
    service: Service = "",
    days: int = Query(30, ge=1, le=365),
):
    filters = _filters(user_id, service, "", days)
    return render(
        request,
        "partials/analytics_summary.html",
        summary=await analytics.summary(session, filters),
        top_users=await analytics.top(session, filters, "user", 5),
        top_models=await analytics.top(session, filters, "model", 5),
        top_services=await analytics.top(session, filters, "service", 5),
        usage=await analytics.usage_by_user(session, filters),
    )


@router.get("/analytics/logs/{log_id}")
async def log_detail(request: Request, session: Db, _: PortalAdmin, log_id: int):
    return render(request, "partials/activity_detail.html", entry=await analytics.log_detail(session, log_id))


@router.get("/analytics/logs")
async def logs(
    request: Request,
    session: Db,
    _: PortalAdmin,
    user_id: str = "",
    service: Service = "",
    status: Status = "",
    days: int = Query(30, ge=1, le=365),
    page: int = Query(1, ge=1),
):
    rows, total = await analytics.logs(session, _filters(user_id, service, status, days), page, 25)
    return render(
        request,
        "partials/logs_table.html",
        logs=rows,
        total=total,
        page=page,
        size=25,
        query={"user_id": user_id, "service": service, "status": status, "days": days},
    )
