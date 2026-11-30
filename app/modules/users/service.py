import uuid
from collections.abc import Iterable, Sequence

from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import ApiError

from app.core.security import hash_password
from app.core.types import utcnow
from app.db.models import AIModel, ApiKey, ModelGrant, Quota, Role, ServiceGrant, User
from app.modules.audit import service as audit
from app.modules.users.schemas import GrantIn, GrantOut, QuotaIn, UserUpdate


async def create_user(
    session: AsyncSession,
    actor_id: uuid.UUID | None,
    *,
    email: str,
    full_name: str,
    role: str,
    password: str,
    ip: str | None = None,
) -> User:
    user = User(
        email=email.lower(),
        full_name=full_name,
        role=role,
        hashed_password=await hash_password(password),
        must_change_password=True,
    )
    session.add(user)
    try:
        await session.flush()
    except IntegrityError as exc:
        raise ApiError(409, "email_exists", "a user with this email already exists") from exc
    audit.record(
        session, actor_id, "user.created", target_type="user", target_id=user.id, details={"role": role}, ip=ip
    )
    await session.commit()
    return user


async def ensure_admin(session: AsyncSession, email: str, password: str) -> bool:
    if await session.scalar(select(func.count()).select_from(User).where(User.role == Role.ADMIN)):
        return False
    await create_user(session, None, email=email, full_name="Administrator", role=Role.ADMIN, password=password)
    return True


async def get_user_by_email(session: AsyncSession, email: str) -> User:
    user = await session.scalar(select(User).where(User.email == email.lower()))
    if user is None:
        raise ApiError(404, "user_not_found", "user not found")
    return user


async def get_user(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await session.get(User, user_id)
    if user is None:
        raise ApiError(404, "user_not_found", "user not found")
    return user


async def emails_by_id(session: AsyncSession, user_ids: Iterable[str]) -> dict[str, str]:
    """Map user id strings, as stored in log entries, to emails."""
    ids = {uuid.UUID(value) for value in user_ids}
    if not ids:
        return {}
    rows = await session.execute(select(User.id, User.email).where(User.id.in_(ids)))
    return {str(user_id): email for user_id, email in rows}


async def get_editable_user(session: AsyncSession, user_id: uuid.UUID) -> User:
    user = await get_user(session, user_id)
    if user.is_deleted:
        raise ApiError(409, "user_deleted", "restore this user before changing it")
    return user


async def list_users(
    session: AsyncSession, *, query: str | None, role: str | None, status: str | None, page: int, size: int
) -> tuple[Sequence[User], int]:
    stmt = select(User)
    if query:
        like = f"%{query.lower()}%"
        stmt = stmt.where(func.lower(User.email).like(like) | func.lower(User.full_name).like(like))
    if role:
        stmt = stmt.where(User.role == role)
    if status == "deleted":
        stmt = stmt.where(User.deleted_at.is_not(None))
    else:
        stmt = stmt.where(User.deleted_at.is_(None))
        if status in ("active", "inactive"):
            stmt = stmt.where(User.is_active == (status == "active"))
    total = await session.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = await session.scalars(
        stmt.order_by(User.created_at.desc(), User.email).offset((page - 1) * size).limit(size)
    )
    return rows.all(), total or 0


async def _ensure_admin_remains(session: AsyncSession, user: User, patch: UserUpdate) -> None:
    demoting = patch.role == Role.STAFF and user.role == Role.ADMIN
    deactivating = patch.is_active is False and user.role == Role.ADMIN and user.is_active
    if not (demoting or deactivating):
        return
    others = await session.scalar(
        select(func.count()).select_from(User).where(User.role == Role.ADMIN, User.is_active, User.id != user.id)
    )
    if not others:
        raise ApiError(409, "last_admin", "at least one active admin is required")


async def update_user(
    session: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, patch: UserUpdate, ip: str | None
) -> User:
    user = await get_editable_user(session, user_id)
    await _ensure_admin_remains(session, user, patch)
    changes = {k: v for k, v in patch.model_dump(exclude_unset=True).items() if v is not None}
    if "email" in changes:
        changes["email"] = changes["email"].lower()
    details = {
        **changes,
        **({"previous_email": user.email} if "email" in changes and changes["email"] != user.email else {}),
    }
    if any(getattr(user, k) != changes[k] for k in changes.keys() & {"email", "role", "is_active"}):
        user.token_version += 1
    for field, value in changes.items():
        setattr(user, field, value)
    audit.record(session, actor_id, "user.updated", target_type="user", target_id=user.id, details=details, ip=ip)
    try:
        await session.commit()
    except IntegrityError as exc:
        raise ApiError(409, "email_exists", "a user with this email already exists") from exc
    return user


async def delete_user_permanently(
    session: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, ip: str | None
) -> None:
    if user_id == actor_id:
        raise ApiError(409, "cannot_delete_self", "you cannot delete your own account")
    user = await get_user(session, user_id)
    audit.record(
        session,
        actor_id,
        "user.deleted",
        target_type="user",
        target_id=user.id,
        details={"email": user.email, "role": user.role},
        ip=ip,
    )
    await session.delete(user)
    await session.commit()


async def soft_delete_user(session: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, ip: str | None) -> User:
    if user_id == actor_id:
        raise ApiError(409, "cannot_delete_self", "you cannot delete your own account")
    user = await get_user(session, user_id)
    if user.is_deleted:
        raise ApiError(409, "already_deleted", "this user is already deleted")
    now = utcnow()
    user.deleted_at, user.is_active = now, False
    user.token_version += 1
    await session.execute(
        update(ApiKey).where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None)).values(revoked_at=now)
    )
    audit.record(
        session,
        actor_id,
        "user.soft_deleted",
        target_type="user",
        target_id=user.id,
        details={"email": user.email, "role": user.role},
        ip=ip,
    )
    await session.commit()
    return user


async def restore_user(session: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, ip: str | None) -> User:
    user = await get_user(session, user_id)
    if not user.is_deleted:
        raise ApiError(409, "not_deleted", "this user is not deleted")
    user.deleted_at, user.is_active = None, True
    user.token_version += 1
    audit.record(session, actor_id, "user.restored", target_type="user", target_id=user.id, ip=ip)
    await session.commit()
    return user


async def reset_password(
    session: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, password: str, ip: str | None
) -> None:
    user = await get_editable_user(session, user_id)
    user.hashed_password = await hash_password(password)
    user.must_change_password = True
    user.token_version += 1
    audit.record(session, actor_id, "user.password_reset", target_type="user", target_id=user.id, ip=ip)
    await session.commit()


async def unlock_user(session: AsyncSession, actor_id: uuid.UUID | None, user_id: uuid.UUID, ip: str | None) -> User:
    user = await get_editable_user(session, user_id)
    user.locked_until, user.failed_login_count = None, 0
    audit.record(session, actor_id, "user.unlocked", target_type="user", target_id=user.id, ip=ip)
    await session.commit()
    return user


async def set_rate_limit(
    session: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, rpm: int | None, ip: str | None
) -> User:
    user = await get_editable_user(session, user_id)
    user.rate_limit_rpm = rpm
    audit.record(
        session, actor_id, "user.rate_limit_set", target_type="user", target_id=user.id, details={"rpm": rpm}, ip=ip
    )
    await session.commit()
    return user


async def get_grants(session: AsyncSession, user_id: uuid.UUID) -> list[GrantOut]:
    services = (await session.scalars(select(ServiceGrant).where(ServiceGrant.user_id == user_id))).all()
    model_rows = (
        await session.execute(
            select(ModelGrant.model_id, AIModel.task)
            .join(AIModel, AIModel.id == ModelGrant.model_id)
            .where(ModelGrant.user_id == user_id)
        )
    ).all()
    return [
        GrantOut(
            service=g.service,
            all_models=g.all_models,
            model_ids=sorted(mid for mid, task in model_rows if task == g.service),
        )
        for g in sorted(services, key=lambda g: g.service)
    ]


async def set_grants(
    session: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, grants: list[GrantIn], ip: str | None
) -> list[GrantOut]:
    await get_editable_user(session, user_id)
    if len({g.service for g in grants}) != len(grants):
        raise ApiError(422, "duplicate_service", "each service may appear only once")
    requested = {mid for g in grants for mid in g.model_ids}
    tasks = (
        dict((await session.execute(select(AIModel.id, AIModel.task).where(AIModel.id.in_(requested)))).all())
        if requested
        else {}
    )
    for grant in grants:
        for model_id in grant.model_ids:
            if tasks.get(model_id) != grant.service:
                raise ApiError(422, "invalid_model", f"model {model_id} does not exist for service '{grant.service}'")
    await session.execute(delete(ServiceGrant).where(ServiceGrant.user_id == user_id))
    await session.execute(delete(ModelGrant).where(ModelGrant.user_id == user_id))
    session.add_all(ServiceGrant(user_id=user_id, service=g.service, all_models=g.all_models) for g in grants)
    session.add_all(ModelGrant(user_id=user_id, model_id=mid) for g in grants for mid in g.model_ids)
    audit.record(
        session,
        actor_id,
        "user.grants_set",
        target_type="user",
        target_id=user_id,
        details={"grants": [g.model_dump() for g in grants]},
        ip=ip,
    )
    await session.commit()
    return await get_grants(session, user_id)


async def set_quotas(
    session: AsyncSession, actor_id: uuid.UUID, user_id: uuid.UUID, quotas: list[QuotaIn], ip: str | None
) -> None:
    await get_editable_user(session, user_id)
    if len({q.service for q in quotas}) != len(quotas):
        raise ApiError(422, "duplicate_service", "each service may appear only once")
    await session.execute(delete(Quota).where(Quota.user_id == user_id))
    session.add_all(Quota(user_id=user_id, **q.model_dump()) for q in quotas)
    audit.record(
        session,
        actor_id,
        "user.quotas_set",
        target_type="user",
        target_id=user_id,
        details={"quotas": [q.model_dump() for q in quotas]},
        ip=ip,
    )
    await session.commit()
