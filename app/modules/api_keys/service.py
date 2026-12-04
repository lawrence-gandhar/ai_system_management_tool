import uuid
from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import undefer
from voice_plugin_sdk import ApiError

from app.core.config import Settings
from app.core.deps import Principal
from app.core.security import decrypt_api_key, encrypt_api_key, generate_api_key
from app.core.types import utcnow
from app.db.models import AIModel, ApiKey, ServiceGrant
from app.modules.api_keys.schemas import ApiKeyCreate, ApiKeyOut
from app.modules.audit import service as audit
from app.modules.models import service as models
from app.runtime.registry import Runtimes

MAX_ACTIVE_KEYS = 25


async def _selectable_models(
    session: AsyncSession, runtimes: Runtimes, actor: Principal, service: str, model_ids: Sequence[int]
) -> list[AIModel]:
    started = {m.id: m for m in await models.started_models(session, runtimes, actor, service)}
    available = {m.id for m in await models.available_models(session, actor, service)}
    chosen: list[AIModel] = []
    for model_id in dict.fromkeys(model_ids):
        if model_id in started:
            chosen.append(started[model_id])
        elif model_id in available:
            raise ApiError(409, "model_not_started", f"model {model_id} is registered but not started")
        else:
            raise ApiError(404, "model_not_available", f"model {model_id} is not a {service} model available to you")
    return chosen


async def create_key(
    session: AsyncSession,
    settings: Settings,
    runtimes: Runtimes,
    actor: Principal,
    data: ApiKeyCreate,
    ip: str | None,
) -> tuple[ApiKey, str]:
    if not actor.is_admin:
        granted = set(await session.scalars(select(ServiceGrant.service).where(ServiceGrant.user_id == actor.user_id)))
        if data.service not in granted:
            raise ApiError(403, "service_not_granted", f"not granted: {data.service}")
    chosen = await _selectable_models(session, runtimes, actor, data.service, data.model_ids)
    if len(await list_keys(session, actor.user_id, active_only=True)) >= MAX_ACTIVE_KEYS:
        raise ApiError(409, "too_many_keys", f"at most {MAX_ACTIVE_KEYS} active keys are allowed")
    material = generate_api_key(settings)
    key = ApiKey(
        user_id=actor.user_id,
        name=data.name,
        prefix=material.prefix,
        key_hash=material.digest,
        key_encrypted=encrypt_api_key(settings, material.key),
        services=[data.service],
        restricted=True,
        models=chosen,
        expires_at=data.expires_at,
    )
    session.add(key)
    await session.flush()
    audit.record(
        session,
        actor.user_id,
        "api_key.created",
        target_type="api_key",
        target_id=key.id,
        details={"services": key.services, "models": [m.name for m in chosen]},
        ip=ip,
    )
    await session.commit()
    return key, material.key


async def list_keys(session: AsyncSession, user_id: uuid.UUID, *, active_only: bool = False) -> Sequence[ApiKey]:
    stmt = select(ApiKey).where(ApiKey.user_id == user_id).order_by(ApiKey.created_at.desc())
    if active_only:
        stmt = stmt.where(ApiKey.revoked_at.is_(None))
    return (await session.scalars(stmt)).all()


async def revoke_key(session: AsyncSession, actor: Principal, key_id: uuid.UUID, ip: str | None) -> ApiKey:
    key = await session.get(ApiKey, key_id)
    if key is None or (key.user_id != actor.user_id and not actor.is_admin):
        raise ApiError(404, "api_key_not_found", "API key not found")
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        audit.record(
            session,
            actor.user_id,
            "api_key.revoked",
            target_type="api_key",
            target_id=key.id,
            details={"owner_id": str(key.user_id)},
            ip=ip,
        )
        await session.commit()
    return key


async def reveal_key(
    session: AsyncSession, settings: Settings, actor: Principal, key_id: uuid.UUID, ip: str | None
) -> str:
    stmt = select(ApiKey).options(undefer(ApiKey.key_encrypted)).where(ApiKey.id == key_id)
    key = await session.scalar(stmt)
    if key is None or key.user_id != actor.user_id:
        raise ApiError(404, "api_key_not_found", "API key not found")
    if key.revoked_at is not None:
        raise ApiError(409, "api_key_revoked", "a revoked key cannot be revealed")
    secret = decrypt_api_key(settings, key.key_encrypted) if key.key_encrypted else None
    if secret is None:
        raise ApiError(409, "api_key_not_recoverable", "this key was created before keys could be revealed; create a new key to use the eye button")
    audit.record(session, actor.user_id, "api_key.revealed", target_type="api_key", target_id=key.id, ip=ip)
    await session.commit()
    return secret


async def delete_key(session: AsyncSession, actor: Principal, key_id: uuid.UUID, ip: str | None) -> None:
    """Removes a revoked key's entry; its request logs stay, no longer linked to a key."""
    key = await session.get(ApiKey, key_id)
    if key is None or (key.user_id != actor.user_id and not actor.is_admin):
        raise ApiError(404, "api_key_not_found", "API key not found")
    if key.revoked_at is None:
        raise ApiError(409, "api_key_not_revoked", "revoke the key before deleting it")
    audit.record(
        session,
        actor.user_id,
        "api_key.deleted",
        target_type="api_key",
        target_id=key.id,
        details={"owner_id": str(key.user_id), "name": key.name},
        ip=ip,
    )
    await session.delete(key)
    await session.commit()


def serialize(key: ApiKey) -> ApiKeyOut:
    return ApiKeyOut.model_validate(key)
