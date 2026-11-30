import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import ApiError

from app.core.config import Settings
from app.core.security import (
    decode_access_token,
    hash_api_key,
    parse_api_key_prefix,
    tokens_match,
)
from app.core.types import as_utc, utcnow
from app.db.models import ApiKey, Role, User
from app.modules.audit import service as audit

ACCESS_COOKIE = "access_token"
CSRF_COOKIE = "csrf_token"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
KEY_TOUCH_INTERVAL = timedelta(minutes=5)


@dataclass(frozen=True)
class Principal:
    user_id: uuid.UUID
    email: str
    role: str
    auth_type: Literal["session", "api_key"]
    rate_limit_rpm: int | None = None
    api_key_id: uuid.UUID | None = None
    key_services: frozenset[str] | None = None
    key_model_ids: frozenset[int] | None = None

    @property
    def is_admin(self) -> bool:
        return self.role == Role.ADMIN


def client_ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def get_settings_dep(request: Request) -> Settings:
    return request.app.state.settings


async def get_db(request: Request) -> AsyncIterator[AsyncSession]:
    async with request.app.state.db.session() as session:
        yield session


Db = Annotated[AsyncSession, Depends(get_db)]


def _credentials(request: Request) -> tuple[str, bool] | None:
    header = request.headers.get("Authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value:
        return value.strip(), False
    cookie = request.cookies.get(ACCESS_COOKIE)
    return (cookie, True) if cookie else None


def _check_csrf(request: Request) -> None:
    if request.method in SAFE_METHODS:
        return
    cookie, header = request.cookies.get(CSRF_COOKIE), request.headers.get(CSRF_HEADER)
    if not cookie or not header or not tokens_match(cookie, header):
        raise ApiError(403, "csrf_failed", "CSRF token missing or invalid")


async def _session_principal(request: Request, session: AsyncSession, token: str, via_cookie: bool) -> Principal:
    claims = decode_access_token(request.app.state.settings, token)
    try:
        user = await session.get(User, uuid.UUID(claims["sub"]))
    except ValueError as exc:
        raise ApiError(401, "invalid_token", "invalid or expired token") from exc
    if user is None or not user.is_active or user.token_version != claims["tv"]:
        raise ApiError(401, "invalid_token", "invalid or expired token")
    if via_cookie:
        _check_csrf(request)
    request.state.must_change_password = user.must_change_password
    return Principal(user.id, user.email, user.role, "session", user.rate_limit_rpm)


async def _api_key_principal(request: Request, session: AsyncSession, key: str) -> Principal:
    app = request.app.state
    ip = client_ip(request)
    if (wait := app.auth_failure_limiter.check(f"key:{ip}", 20)) is not None:
        raise ApiError(429, "too_many_attempts", "too many failed attempts", headers={"Retry-After": str(int(wait))})
    prefix = parse_api_key_prefix(key)
    record = await session.scalar(select(ApiKey).where(ApiKey.prefix == prefix)) if prefix else None
    valid = record is not None and tokens_match(record.key_hash, hash_api_key(app.settings, key))
    now = utcnow()
    user = await session.get(User, record.user_id) if valid else None
    valid = (
        valid
        and user.is_active
        and record.revoked_at is None
        and (record.expires_at is None or as_utc(record.expires_at) > now)
    )
    if not valid:
        app.auth_failure_limiter.record(f"key:{ip}")
        audit.record(session, None, "api_key.auth_failed", details={"prefix": prefix}, ip=ip)
        await session.commit()
        raise ApiError(401, "invalid_api_key", "invalid, expired or revoked API key")
    if record.last_used_at is None or now - as_utc(record.last_used_at) > KEY_TOUCH_INTERVAL:
        record.last_used_at = now
        await session.commit()
    request.state.must_change_password = user.must_change_password
    request.state.principal = Principal(
        user.id,
        user.email,
        user.role,
        "api_key",
        user.rate_limit_rpm,
        record.id,
        frozenset(record.services),
        frozenset(m.id for m in record.models) if record.restricted else None,
    )
    return request.state.principal


async def _authenticate(request: Request, session: AsyncSession, *, allow_api_key: bool) -> Principal:
    found = _credentials(request)
    if found is None:
        raise ApiError(401, "not_authenticated", "authentication required", headers={"WWW-Authenticate": "Bearer"})
    token, via_cookie = found
    if token.startswith("vk_"):
        if not allow_api_key:
            raise ApiError(401, "api_key_not_allowed", "API keys cannot be used on this endpoint")
        return await _api_key_principal(request, session, token)
    principal = await _session_principal(request, session, token, via_cookie)
    request.state.principal = principal
    return principal


def _require_password_changed(request: Request) -> None:
    if getattr(request.state, "must_change_password", False):
        raise ApiError(403, "password_change_required", "password change required")


async def current_user_pending_ok(request: Request, session: Db) -> Principal:
    return await _authenticate(request, session, allow_api_key=False)


async def current_user(request: Request, session: Db) -> Principal:
    principal = await _authenticate(request, session, allow_api_key=False)
    _require_password_changed(request)
    return principal


async def service_principal(request: Request, session: Db) -> Principal:
    principal = await _authenticate(request, session, allow_api_key=True)
    _require_password_changed(request)
    request.state.principal = principal
    return principal


async def require_admin(principal: Annotated[Principal, Depends(current_user)]) -> Principal:
    if not principal.is_admin:
        raise ApiError(403, "forbidden", "admin role required")
    return principal


CurrentUser = Annotated[Principal, Depends(current_user)]
CurrentUserPending = Annotated[Principal, Depends(current_user_pending_ok)]
Admin = Annotated[Principal, Depends(require_admin)]


def resolve_target(actor: Principal, user_id: uuid.UUID | None) -> uuid.UUID:
    if user_id is None or user_id == actor.user_id:
        return actor.user_id
    if not actor.is_admin:
        raise ApiError(403, "forbidden", "cannot access another user's data")
    return user_id
