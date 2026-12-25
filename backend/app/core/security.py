import asyncio
import hashlib
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import Argon2Error, InvalidHashError

from app.core.config import Settings

_hasher = PasswordHasher()
# Checked when an account does not exist, so that both cases take similar time.
_dummy_hash = _hasher.hash(secrets.token_urlsafe(16))
# Each hash uses 64 MB; the limit stops a login flood from exhausting memory.
_slots = asyncio.Semaphore(4)


async def hash_password(password: str) -> str:
    async with _slots:
        return await asyncio.to_thread(_hasher.hash, password)


def _verify(stored: str, password: str) -> bool:
    try:
        return _hasher.verify(stored, password)
    except (Argon2Error, InvalidHashError):
        return False


async def verify_password(stored: str | None, password: str) -> bool:
    async with _slots:
        ok = await asyncio.to_thread(_verify, stored or _dummy_hash, password)
    return ok and stored is not None


def sha256(value: str) -> bytes:
    return hashlib.sha256(value.encode()).digest()


def new_tenant_token(tenant_id: UUID) -> str:
    """Opaque token with its tenant in front, so row-level security can be set before lookup."""
    return f"{tenant_id.hex}.{secrets.token_urlsafe(32)}"


def tenant_of_token(token: str) -> UUID | None:
    try:
        return UUID(hex=token.split(".", 1)[0])
    except ValueError:
        return None


def create_access_token(
    settings: Settings, subject: UUID, audience: str, **claims: Any
) -> tuple[str, int]:
    kid, key = next(iter(settings.signing_keys.items()))
    now = datetime.now(UTC)
    ttl = timedelta(minutes=settings.access_token_minutes)
    token = jwt.encode(
        {"sub": str(subject), "aud": audience, "iat": now, "exp": now + ttl, **claims},
        key,
        algorithm="HS256",
        headers={"kid": kid},
    )
    return token, int(ttl.total_seconds())


def decode_access_token(settings: Settings, token: str, audience: str) -> dict[str, Any] | None:
    try:
        key = settings.signing_keys.get(jwt.get_unverified_header(token).get("kid", ""))
        if key is None:
            return None
        claims: dict[str, Any] = jwt.decode(
            token,
            key,
            algorithms=["HS256"],
            audience=audience,
            options={"require": ["exp", "sub", "aud"]},
        )
        return claims
    except jwt.PyJWTError:
        return None
