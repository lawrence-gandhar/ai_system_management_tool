import uuid

from fastapi import APIRouter, Depends, Request, Response

from app.core.deps import Admin, CurrentUser, Db, client_ip, get_settings_dep
from app.modules.api_keys import service
from app.modules.api_keys.schemas import ApiKeyCreate, ApiKeyCreated, ApiKeyOut, ApiKeyRevealed
from app.modules.users.service import get_user

me_router = APIRouter(prefix="/me/api-keys", tags=["me"])
router = APIRouter(prefix="/admin", tags=["admin: api keys"])


@me_router.get("", response_model=list[ApiKeyOut])
async def list_my_keys(session: Db, principal: CurrentUser):
    return await service.list_keys(session, principal.user_id)


@me_router.post("", response_model=ApiKeyCreated, status_code=201)
async def create_my_key(
    body: ApiKeyCreate, request: Request, session: Db, principal: CurrentUser, settings=Depends(get_settings_dep)
):
    key, secret = await service.create_key(
        session, settings, request.app.state.runtimes, principal, body, client_ip(request)
    )
    return ApiKeyCreated(**service.serialize(key).model_dump(), key=secret)


@me_router.get("/{key_id}/reveal", response_model=ApiKeyRevealed)
async def reveal_my_key(
    key_id: uuid.UUID,
    request: Request,
    response: Response,
    session: Db,
    principal: CurrentUser,
    settings=Depends(get_settings_dep),
):
    response.headers["Cache-Control"] = "no-store"
    return ApiKeyRevealed(key=await service.reveal_key(session, settings, principal, key_id, client_ip(request)))


@me_router.delete("/{key_id}", response_model=ApiKeyOut)
async def revoke_my_key(key_id: uuid.UUID, request: Request, session: Db, principal: CurrentUser):
    key = await service.revoke_key(session, principal, key_id, client_ip(request))
    return service.serialize(key)


@me_router.delete("/{key_id}/permanent", status_code=204)
async def delete_my_key(key_id: uuid.UUID, request: Request, session: Db, principal: CurrentUser):
    await service.delete_key(session, principal, key_id, client_ip(request))


@router.get("/users/{user_id}/api-keys", response_model=list[ApiKeyOut])
async def list_user_keys(user_id: uuid.UUID, session: Db, _: Admin):
    await get_user(session, user_id)
    return await service.list_keys(session, user_id)


@router.delete("/api-keys/{key_id}", response_model=ApiKeyOut)
async def revoke_any_key(key_id: uuid.UUID, request: Request, session: Db, admin: Admin):
    key = await service.revoke_key(session, admin, key_id, client_ip(request))
    return service.serialize(key)


@router.delete("/api-keys/{key_id}/permanent", status_code=204)
async def delete_any_key(key_id: uuid.UUID, request: Request, session: Db, admin: Admin):
    await service.delete_key(session, admin, key_id, client_ip(request))
