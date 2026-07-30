"""Database operations and rules for accounts and token revocation.

Everything that reads or writes a `User` or a `RevokedToken` goes through here.
Routers get plain objects and domain exceptions back — no `HTTPException` is
raised in this module, so the same functions are usable from a CLI, a seeding
script or a test without a request in scope.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import security
from app.models.revoked_token import RevokedToken
from app.models.user import User
from app.schemas.auth import UserCreate

logger = logging.getLogger(__name__)


class AuthError(Exception):
    """Base class for expected, client-caused auth failures."""


class EmailAlreadyRegistered(AuthError):
    def __init__(self) -> None:
        super().__init__("An account with this email address already exists")


class UsernameTaken(AuthError):
    def __init__(self) -> None:
        super().__init__("This username is already taken")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


# -------------------------------------------------------------------- lookup
async def get_user_by_id(db: AsyncSession, user_id: str) -> User | None:
    return await db.get(User, user_id)


async def get_user_by_email(db: AsyncSession, email: str) -> User | None:
    return await db.scalar(select(User).where(User.email == email.strip().lower()))


async def get_user_by_username(db: AsyncSession, username: str) -> User | None:
    return await db.scalar(select(User).where(User.username == username.strip().lower()))


async def get_user_by_identifier(db: AsyncSession, identifier: str) -> User | None:
    """Find a user by either email or username.

    One query over both columns rather than a branch on '@': an email column
    can never collide with a username column, because usernames are forbidden
    from containing '@' at validation time.
    """
    normalised = identifier.strip().lower()
    if not normalised:
        return None
    return await db.scalar(
        select(User).where(or_(User.email == normalised, User.username == normalised))
    )


# -------------------------------------------------------------- registration
async def register_user(db: AsyncSession, payload: UserCreate) -> User:
    """Create an account, hashing the password before it is ever persisted.

    Checks for collisions up front to give a useful message, then commits
    inside a try: between the check and the insert another request can claim the
    same address, and the unique indexes — not the check — are what actually
    guarantee one account per email.
    """
    if await get_user_by_email(db, payload.email) is not None:
        raise EmailAlreadyRegistered()
    if await get_user_by_username(db, payload.username) is not None:
        raise UsernameTaken()

    # The very first account is the administrator. A single-tenant deployment
    # then needs no bootstrap script, and every later signup is an ordinary
    # user because the table is no longer empty.
    is_first_user = (await db.scalar(select(func.count()).select_from(User))) == 0

    user = User(
        email=payload.email,
        username=payload.username,
        hashed_password=security.hash_password(payload.password),
        is_admin=is_first_user,
    )
    db.add(user)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        # Lost the race. Re-read to say which field lost, and fall back to the
        # email message if the constraint name is not something we recognise.
        if await get_user_by_username(db, payload.username) is not None:
            raise UsernameTaken() from exc
        raise EmailAlreadyRegistered() from exc

    await db.refresh(user)
    logger.info("Registered user %s (admin=%s)", user.username, user.is_admin)
    return user


# ------------------------------------------------------------ authentication
async def authenticate_user(
    db: AsyncSession, identifier: str, password: str
) -> User | None:
    """Return the user if the credentials are good, else None.

    Deliberately gives one undifferentiated answer for "no such account",
    "wrong password" and "account disabled". The caller turns all three into the
    same 401, and the dummy-hash branch keeps the timing from distinguishing
    them either.
    """
    user = await get_user_by_identifier(db, identifier)
    if user is None:
        security.verify_password(password, security.dummy_password_hash())
        return None
    if not security.verify_password(password, user.hashed_password):
        return None
    if not user.is_active:
        logger.info("Rejected login for deactivated user %s", user.username)
        return None
    return user


async def record_successful_login(db: AsyncSession, user: User) -> None:
    user.last_login_at = _utcnow()
    await db.commit()


# --------------------------------------------------------- token revocation
async def revoke_token(
    db: AsyncSession, *, jti: str, user_id: str, expires_at: datetime
) -> None:
    """Add a token to the denylist (idempotent).

    Logging out twice with the same token is not an error, so a second call for
    a `jti` already present is a no-op rather than an integrity failure.
    """
    if await db.get(RevokedToken, jti) is not None:
        return
    db.add(RevokedToken(jti=jti, user_id=user_id, expires_at=expires_at))
    try:
        await db.commit()
    except IntegrityError:
        # Concurrent logout with the same token inserted it first — which is
        # exactly the state we wanted.
        await db.rollback()


async def is_token_revoked(db: AsyncSession, jti: str) -> bool:
    """Whether this token was logged out. One primary-key lookup per request."""
    return await db.get(RevokedToken, jti) is not None


async def purge_expired_revocations(db: AsyncSession) -> int:
    """Delete denylist rows for tokens that have expired on their own.

    Called opportunistically from logout, so the table needs no scheduled job:
    once a token is past `exp` it fails signature validation anyway and the row
    can no longer change any decision.
    """
    result = await db.execute(
        delete(RevokedToken).where(RevokedToken.expires_at < _utcnow())
    )
    await db.commit()
    return result.rowcount or 0
