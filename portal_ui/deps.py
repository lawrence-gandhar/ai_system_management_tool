from typing import Annotated

from fastapi import Depends, Request
from voice_plugin_sdk import ApiError

from app.core.deps import Db, Principal, current_user, current_user_pending_ok


class PortalRedirect(Exception):
    def __init__(self, url: str):
        self.url = url


async def portal_user(request: Request, session: Db) -> Principal:
    try:
        return await current_user(request, session)
    except ApiError as exc:
        if exc.code == "password_change_required":
            raise PortalRedirect("/portal/password") from exc
        if exc.status_code == 401:
            raise PortalRedirect("/portal/login") from exc
        raise


async def portal_user_pending(request: Request, session: Db) -> Principal:
    try:
        return await current_user_pending_ok(request, session)
    except ApiError as exc:
        if exc.status_code == 401:
            raise PortalRedirect("/portal/login") from exc
        raise


async def portal_admin(principal: Annotated[Principal, Depends(portal_user)]) -> Principal:
    if not principal.is_admin:
        raise ApiError(403, "forbidden", "admin role required")
    return principal


PortalUser = Annotated[Principal, Depends(portal_user)]
PortalUserPending = Annotated[Principal, Depends(portal_user_pending)]
PortalAdmin = Annotated[Principal, Depends(portal_admin)]
