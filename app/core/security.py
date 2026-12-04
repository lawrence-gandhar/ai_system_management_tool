import base64
import hashlib
import hmac
import secrets
import uuid
from datetime import timedelta
from typing import NamedTuple

import anyio.to_thread
import bcrypt
import jwt
from cryptography.fernet import Fernet, InvalidToken
from voice_plugin_sdk import ApiError

from app.core.config import Settings
from app.core.types import utcnow
from app.db.models import User

ALGORITHM = "HS256"
API_KEY_PREFIX = "vk"


def _prehash(password: str) -> bytes:
    return base64.b64encode(hashlib.sha256(password.encode()).digest())


async def hash_password(password: str) -> str:
    return await anyio.to_thread.run_sync(lambda: bcrypt.hashpw(_prehash(password), bcrypt.gensalt(12)).decode())


async def verify_password(password: str, hashed: str) -> bool:
    return await anyio.to_thread.run_sync(lambda: bcrypt.checkpw(_prehash(password), hashed.encode()))


_dummy_hash: str | None = None


async def burn_password_check(password: str) -> None:
    global _dummy_hash
    _dummy_hash = _dummy_hash or await hash_password(secrets.token_hex(16))
    await verify_password(password, _dummy_hash)


def create_access_token(settings: Settings, user: User) -> str:
    now = utcnow()
    claims = {
        "sub": str(user.id),
        "tv": user.token_version,
        "iat": now,
        "exp": now + timedelta(minutes=settings.jwt_expire_minutes),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm=ALGORITHM)


def decode_access_token(settings: Settings, token: str) -> dict:
    try:
        return jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[ALGORITHM],
            options={"require": ["exp", "sub", "tv"]},
        )
    except jwt.PyJWTError as exc:
        raise ApiError(401, "invalid_token", "invalid or expired token") from exc


class ApiKeyMaterial(NamedTuple):
    key: str
    prefix: str
    digest: str


def hash_api_key(settings: Settings, key: str) -> str:
    return hmac.new(settings.api_key_pepper.get_secret_value().encode(), key.encode(), hashlib.sha256).hexdigest()


def _vault(settings: Settings) -> Fernet:
    digest = hashlib.sha256(b"api-key-vault:" + settings.api_key_pepper.get_secret_value().encode()).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_api_key(settings: Settings, key: str) -> str:
    return _vault(settings).encrypt(key.encode()).decode()


def decrypt_api_key(settings: Settings, token: str) -> str | None:
    try:
        return _vault(settings).decrypt(token.encode()).decode()
    except InvalidToken:
        return None


def generate_api_key(settings: Settings) -> ApiKeyMaterial:
    prefix = secrets.token_hex(4)
    key = f"{API_KEY_PREFIX}_{prefix}_{secrets.token_urlsafe(32)}"
    return ApiKeyMaterial(key, prefix, hash_api_key(settings, key))


def parse_api_key_prefix(key: str) -> str | None:
    parts = key.split("_", 2)
    return parts[1] if len(parts) == 3 and parts[0] == API_KEY_PREFIX and parts[1] and parts[2] else None


def new_csrf_token() -> str:
    return secrets.token_urlsafe(32)


def tokens_match(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode(), b.encode())
