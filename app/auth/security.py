"""Password hashing and JWT primitives.

Pure functions over strings, bytes and datetimes: nothing here touches the
database or the request. That split is deliberate — it is what lets the token
format be unit-tested without a session, and it keeps the two genuinely
security-critical decisions (how a password is stored, what a token asserts) in
one small file rather than spread across routers.

Anything that needs a `User` row lives in `app.services.auth_service`;
anything that needs a `Request` lives in `app.auth.dependencies`.
"""
from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any, Final

import bcrypt
import jwt

from app.config import Settings, get_settings

# bcrypt hashes at most the first 72 bytes of a password and ignores the rest.
# Silently truncating means "correct horse battery staple ..." and the same
# prefix with a different tail become the same password, so the limit is
# enforced up front instead — in bytes, because a 30-character emoji password
# can exceed 72 bytes.
BCRYPT_MAX_PASSWORD_BYTES: Final = 72

TOKEN_TYPE_ACCESS: Final = "access"


@lru_cache(maxsize=1)
def dummy_password_hash() -> str:
    """A real hash of an unguessable password, for the failed-lookup path.

    `auth_service` verifies against this when no user matches, so a login for
    an unregistered address costs about the same as one for a real account.
    Skipping the work would let response time answer "is this email
    registered?" — the enumeration oracle that hiding it behind a generic
    error message is supposed to close.

    Generated at first use rather than hardcoded so it is always a valid hash
    at the configured work factor.
    """
    return hash_password(secrets.token_urlsafe(32))


class TokenError(Exception):
    """A token could not be decoded, or said something unacceptable.

    `detail` is safe to return to the client: it distinguishes expiry (worth
    telling the user, since re-authenticating fixes it) from every other
    failure, which collapses to a single generic message rather than narrating
    how the token was malformed.
    """

    def __init__(self, detail: str = "Could not validate credentials") -> None:
        super().__init__(detail)
        self.detail = detail


class ExpiredTokenError(TokenError):
    def __init__(self) -> None:
        super().__init__("Access token has expired")


@dataclass(frozen=True, slots=True)
class TokenClaims:
    """The subset of a validated token's claims the application acts on."""

    user_id: str
    jti: str
    expires_at: datetime
    issued_at: datetime
    is_admin: bool


@dataclass(frozen=True, slots=True)
class IssuedToken:
    """A freshly minted token, plus the metadata the caller has to report.

    `jti` and `expires_at` are returned rather than re-decoded because logout
    needs the id to revoke and the expiry to know when the denylist row can be
    dropped.
    """

    token: str
    jti: str
    expires_at: datetime

    @property
    def expires_in(self) -> int:
        """Seconds until expiry, as OAuth2 clients expect."""
        return max(0, int((self.expires_at - _utcnow()).total_seconds()))


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------- passwords
def hash_password(password: str, *, settings: Settings | None = None) -> str:
    """Hash a plaintext password with a per-password random salt."""
    settings = settings or get_settings()
    encoded = _encode_password(password)
    return bcrypt.hashpw(encoded, bcrypt.gensalt(rounds=settings.bcrypt_rounds)).decode()


def verify_password(password: str, hashed_password: str) -> bool:
    """Constant-time check of a plaintext password against a stored hash.

    Returns False rather than raising for a malformed or truncated hash: a
    corrupt row should fail the login, not 500 the endpoint.
    """
    try:
        return bcrypt.checkpw(_encode_password(password), hashed_password.encode())
    except (ValueError, TypeError):
        return False


def _encode_password(password: str) -> bytes:
    encoded = password.encode("utf-8")
    if len(encoded) > BCRYPT_MAX_PASSWORD_BYTES:
        # Callers reach this only by bypassing the Pydantic layer, which
        # already rejects over-long passwords with a 422.
        raise ValueError(
            f"password must be at most {BCRYPT_MAX_PASSWORD_BYTES} bytes long"
        )
    return encoded


# ------------------------------------------------------------------ tokens
def create_access_token(
    *,
    user_id: str,
    is_admin: bool = False,
    settings: Settings | None = None,
    expires_delta: timedelta | None = None,
) -> IssuedToken:
    """Mint a signed access token for `user_id`.

    `is_admin` rides along as a claim so the common authorization check needs
    no extra query, but it is only ever a hint: anything destructive re-reads
    the flag from the user row loaded by `get_current_user`, so demoting an
    admin takes effect immediately instead of at the token's expiry.
    """
    settings = settings or get_settings()
    now = _utcnow()
    expires_at = now + (
        expires_delta or timedelta(minutes=settings.access_token_expire_minutes)
    )
    jti = secrets.token_urlsafe(24)
    payload: dict[str, Any] = {
        "sub": str(user_id),
        "jti": jti,
        "typ": TOKEN_TYPE_ACCESS,
        "adm": bool(is_admin),
        "iss": settings.jwt_issuer,
        "iat": int(now.timestamp()),
        "nbf": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    token = jwt.encode(payload, settings.jwt_secret_key, algorithm=settings.jwt_algorithm)
    return IssuedToken(token=token, jti=jti, expires_at=expires_at)


def decode_access_token(token: str, *, settings: Settings | None = None) -> TokenClaims:
    """Verify a token's signature and claims, or raise `TokenError`.

    Pinning `algorithms` to the single configured algorithm is what stops the
    classic `alg: none` / HS256-vs-RS256 confusion attacks — the header never
    gets to choose how it is verified.
    """
    settings = settings or get_settings()
    try:
        payload = jwt.decode(
            token,
            settings.jwt_secret_key,
            algorithms=[settings.jwt_algorithm],
            issuer=settings.jwt_issuer,
            options={"require": ["exp", "iat", "nbf", "sub", "jti"]},
        )
    except jwt.ExpiredSignatureError as exc:
        raise ExpiredTokenError() from exc
    except jwt.PyJWTError as exc:
        # Signature failures, bad issuer, missing claims, garbage input: all
        # one indistinguishable answer, so probing tells an attacker nothing.
        raise TokenError() from exc

    if payload.get("typ") != TOKEN_TYPE_ACCESS:
        # Guards against a future refresh/verification token being replayed
        # here as if it granted API access.
        raise TokenError("Token is not an access token")

    subject = payload.get("sub")
    if not isinstance(subject, str) or not subject:
        raise TokenError()

    return TokenClaims(
        user_id=subject,
        jti=str(payload["jti"]),
        expires_at=datetime.fromtimestamp(payload["exp"], tz=timezone.utc),
        issued_at=datetime.fromtimestamp(payload["iat"], tz=timezone.utc),
        is_admin=bool(payload.get("adm", False)),
    )
