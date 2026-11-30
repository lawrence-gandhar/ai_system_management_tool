from typing import Annotated

from fastapi import APIRouter, Query, Request

from app.core.deps import Db
from app.modules.system import service
from portal_ui.deps import PortalAdmin
from portal_ui.rendering import PortalRoute, render
from portal_ui.routes.logs import LogForm, log_view

router = APIRouter(prefix="/portal", route_class=PortalRoute, include_in_schema=False)

Days = Annotated[int, Query(ge=1, le=365)]


@router.get("/system")
async def system_page(request: Request, principal: PortalAdmin):
    return render(request, "system.html", principal=principal)


@router.get("/system/resources")
async def resources(request: Request, _: PortalAdmin):
    return render(
        request,
        "partials/system_resources.html",
        snap=await request.app.state.host_metrics.snapshot(),
        settings=request.app.state.settings,
    )


@router.get("/system/summary")
async def summary(request: Request, _: PortalAdmin):
    return render(
        request,
        "partials/system_summary.html",
        snap=await request.app.state.host_metrics.snapshot(),
        settings=request.app.state.settings,
    )


@router.get("/system/models")
async def models(request: Request, session: Db, _: PortalAdmin):
    inventory = await service.model_inventory(session, request.app.state.runtimes)
    return render(request, "partials/system_models.html", inv=inventory)


@router.get("/system/usage")
async def usage(request: Request, session: Db, _: PortalAdmin, days: Days = 30):
    return render(request, "partials/system_usage.html", usage=await service.model_usage(session, days))


@router.get("/ollama")
async def ollama_page(request: Request, session: Db, principal: PortalAdmin):
    view = await log_view(request, session, principal, LogForm(preset="ollama", range="30d"))
    return render(request, "ollama.html", **view)


@router.get("/ollama/status")
async def ollama_status(request: Request, _: PortalAdmin):
    return render(
        request,
        "partials/ollama_status.html",
        status=request.app.state.monitor.status("llm"),
        monitor_enabled=request.app.state.settings.runtime_monitor_enabled,
    )
