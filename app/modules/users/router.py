import uuid
from typing import Annotated

from fastapi import APIRouter, Query, Request, Response

from app.core.deps import Admin, Db, client_ip
from app.core.types import Page, Paged, PageSize
from app.modules.usage.schemas import QuotaStatus
from app.modules.usage.service import quota_status
from app.modules.users import service
from app.modules.users.schemas import (
    DeleteMode,
    GrantIn,
    GrantOut,
    PasswordReset,
    QuotaIn,
    RateLimitIn,
    RoleName,
    UserCreate,
    UserOut,
    UserStatus,
    UserUpdate,
)

router = APIRouter(prefix="/admin/users", tags=["admin: users"])


@router.get("", response_model=Paged[UserOut])
async def list_users(
    session: Db,
    _: Admin,
    q: Annotated[str | None, Query(max_length=100)] = None,
    role: RoleName | None = None,
    status: UserStatus | None = None,
    page: Page = 1,
    size: PageSize = 50,
):
    items, total = await service.list_users(session, query=q, role=role, status=status, page=page, size=size)
    return Paged[UserOut](items=items, total=total, page=page, size=size)


@router.post("", response_model=UserOut, status_code=201)
async def create_user(body: UserCreate, request: Request, session: Db, admin: Admin):
    return await service.create_user(
        session,
        admin.user_id,
        email=body.email,
        full_name=body.full_name,
        role=body.role,
        password=body.password,
        ip=client_ip(request),
    )


@router.get("/{user_id}", response_model=UserOut)
async def get_user(user_id: uuid.UUID, session: Db, _: Admin):
    return await service.get_user(session, user_id)


@router.patch("/{user_id}", response_model=UserOut)
async def update_user(user_id: uuid.UUID, body: UserUpdate, request: Request, session: Db, admin: Admin):
    return await service.update_user(session, admin.user_id, user_id, body, client_ip(request))


@router.delete("/{user_id}", status_code=204)
async def delete_user(user_id: uuid.UUID, mode: DeleteMode, request: Request, session: Db, admin: Admin):
    action = service.soft_delete_user if mode == "soft" else service.delete_user_permanently
    await action(session, admin.user_id, user_id, client_ip(request))
    return Response(status_code=204)


@router.post("/{user_id}/restore", response_model=UserOut)
async def restore_user(user_id: uuid.UUID, request: Request, session: Db, admin: Admin):
    return await service.restore_user(session, admin.user_id, user_id, client_ip(request))


@router.post("/{user_id}/reset-password", status_code=204)
async def reset_password(user_id: uuid.UUID, body: PasswordReset, request: Request, session: Db, admin: Admin):
    await service.reset_password(session, admin.user_id, user_id, body.password, client_ip(request))
    return Response(status_code=204)


@router.post("/{user_id}/unlock", response_model=UserOut)
async def unlock(user_id: uuid.UUID, request: Request, session: Db, admin: Admin):
    return await service.unlock_user(session, admin.user_id, user_id, client_ip(request))


@router.put("/{user_id}/rate-limit", response_model=UserOut)
async def set_rate_limit(user_id: uuid.UUID, body: RateLimitIn, request: Request, session: Db, admin: Admin):
    return await service.set_rate_limit(session, admin.user_id, user_id, body.rpm, client_ip(request))


@router.get("/{user_id}/grants", response_model=list[GrantOut])
async def get_grants(user_id: uuid.UUID, session: Db, _: Admin):
    await service.get_user(session, user_id)
    return await service.get_grants(session, user_id)


@router.put("/{user_id}/grants", response_model=list[GrantOut])
async def set_grants(user_id: uuid.UUID, body: list[GrantIn], request: Request, session: Db, admin: Admin):
    return await service.set_grants(session, admin.user_id, user_id, body, client_ip(request))


@router.get("/{user_id}/quotas", response_model=list[QuotaStatus])
async def get_quotas(user_id: uuid.UUID, session: Db, _: Admin):
    await service.get_user(session, user_id)
    return await quota_status(session, user_id)


@router.put("/{user_id}/quotas", response_model=list[QuotaStatus])
async def set_quotas(user_id: uuid.UUID, body: list[QuotaIn], request: Request, session: Db, admin: Admin):
    await service.set_quotas(session, admin.user_id, user_id, body, client_ip(request))
    return await quota_status(session, user_id)
