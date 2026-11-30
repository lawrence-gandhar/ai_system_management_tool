from fastapi import APIRouter, Request

from app.core.deps import Admin, Db, client_ip
from app.modules.plugins import service
from app.modules.plugins.schemas import PluginOut, PluginPatch

router = APIRouter(prefix="/admin/plugins", tags=["admin: plugins"])


@router.get("", response_model=list[PluginOut])
async def list_plugins(request: Request, _: Admin):
    return service.listing(request.app.state.plugins)


@router.patch("/{name}", response_model=list[PluginOut])
async def set_enabled(name: str, body: PluginPatch, request: Request, session: Db, admin: Admin):
    registry = request.app.state.plugins
    await service.set_enabled(session, registry, admin.user_id, name, body.enabled, client_ip(request))
    return service.listing(registry)
