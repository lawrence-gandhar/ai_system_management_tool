from datetime import timedelta

from fastapi import Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from voice_plugin_sdk import ApiError

from app.core.config import Settings
from app.core.deps import ACCESS_COOKIE, CSRF_COOKIE
from app.core.ratelimit import SlidingWindowLimiter
from app.core.security import (
    burn_password_check,
    create_access_token,
    hash_password,
    new_csrf_token,
    verify_password,
)
from app.core.types import as_utc, utcnow
from app.db.models import User
from app.modules.audit import service as audit

LOGIN_ATTEMPTS_PER_MINUTE = 10


def _invalid() -> ApiError:
    return ApiError(401, "invalid_credentials", "invalid email or password")


async def authenticate(
    session: AsyncSession, settings: Settings, limiter: SlidingWindowLimiter, email: str, password: str, ip: str | None
) -> tuple[User, str]:
    email = email.lower()
    if (wait := limiter.hit(f"login:{ip}:{email}", LOGIN_ATTEMPTS_PER_MINUTE)) is not None:
        raise ApiError(429, "too_many_attempts", "too many login attempts", headers={"Retry-After": str(int(wait))})
    user = await session.scalar(select(User).where(User.email == email))
    now = utcnow()
    if user is None or not user.is_active:
        await burn_password_check(password)
        audit.record(session, None, "auth.login_failed", details={"email": email}, ip=ip)
        await session.commit()
        raise _invalid()
    if user.locked_until and as_utc(user.locked_until) > now:
        audit.record(session, user.id, "auth.login_locked", ip=ip)
        await session.commit()
        raise ApiError(429, "account_locked", "account temporarily locked")
    if not await verify_password(password, user.hashed_password):
        user.failed_login_count += 1
        if user.failed_login_count >= settings.login_max_attempts:
            user.locked_until = now + timedelta(minutes=settings.login_lockout_minutes)
            user.failed_login_count = 0
        audit.record(session, user.id, "auth.login_failed", ip=ip)
        await session.commit()
        raise _invalid()
    user.failed_login_count, user.locked_until, user.last_login_at = 0, None, now
    audit.record(session, user.id, "auth.login", ip=ip)
    await session.commit()
    return user, create_access_token(settings, user)


async def change_password(
    session: AsyncSession, settings: Settings, user_id, current: str, new: str, ip: str | None
) -> str:
    user = await session.get(User, user_id)
    if not await verify_password(current, user.hashed_password):
        raise ApiError(400, "invalid_password", "current password is incorrect")
    if current == new:
        raise ApiError(422, "password_unchanged", "new password must differ from the current one")
    user.hashed_password = await hash_password(new)
    user.must_change_password = False
    user.token_version += 1
    audit.record(session, user.id, "auth.password_changed", target_type="user", target_id=user.id, ip=ip)
    await session.commit()
    return create_access_token(settings, user)


def set_session_cookies(response: Response, settings: Settings, token: str) -> None:
    max_age = settings.jwt_expire_minutes * 60
    common = {"max_age": max_age, "secure": settings.cookie_secure, "samesite": "lax", "path": "/"}
    response.set_cookie(ACCESS_COOKIE, token, httponly=True, **common)
    response.set_cookie(CSRF_COOKIE, new_csrf_token(), httponly=False, **common)


def clear_session_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")
