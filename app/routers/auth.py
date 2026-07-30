"""Registration, login, identity and logout.

The only public endpoints in the application — everything else requires a token
minted here. Two login routes exist on purpose: `/auth/login` takes JSON, which
is what the browser client sends, and `/auth/token` takes an OAuth2 password
form, which is what the Authorize button in `/docs` and generated OAuth2 clients
send. Both funnel into one `_issue_token` so there is a single place where
credentials are checked and a token is created.
"""
from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import security
from app.auth.dependencies import CurrentUser, TokenClaimsDep
from app.auth.rate_limit import InMemoryRateLimiter
from app.config import Settings, get_settings
from app.database import get_db
from app.models.user import User
from app.schemas.auth import ActionResult, LoginRequest, TokenOut, UserCreate, UserOut
from app.services import auth_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/auth", tags=["auth"])

_settings = get_settings()

# Module-level so the counters survive between requests. See rate_limit.py for
# the single-process caveat.
_login_limiter = InMemoryRateLimiter(
    max_attempts=_settings.login_max_attempts,
    window_seconds=_settings.login_attempt_window_seconds,
)
_registration_limiter = InMemoryRateLimiter(
    max_attempts=_settings.login_max_attempts,
    window_seconds=_settings.login_attempt_window_seconds,
)

INVALID_CREDENTIALS = "Incorrect username or password"


def _client_key(request: Request, identifier: str = "") -> str:
    """Throttle key: client address plus the identifier being attempted.

    Including the identifier means one attacker spraying many accounts is
    throttled per account as well as per address, and a shared NAT does not lock
    out every user behind it at once.
    """
    client = request.client.host if request.client else "unknown"
    return f"{client}|{identifier}"


def _enforce_limit(limiter: InMemoryRateLimiter, key: str) -> None:
    decision = limiter.check(key)
    if decision.allowed:
        return
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many attempts. Please wait and try again.",
        headers={"Retry-After": str(decision.retry_after_seconds)},
    )


async def _issue_token(
    db: AsyncSession,
    request: Request,
    identifier: str,
    password: str,
    settings: Settings,
) -> TokenOut:
    """Check credentials and mint a token, or raise 401.

    Every failure gives the same message and status regardless of cause: an
    error that distinguishes "no such user" from "wrong password" is a free
    account-enumeration oracle.
    """
    key = _client_key(request, identifier)
    _enforce_limit(_login_limiter, key)

    user = await auth_service.authenticate_user(db, identifier, password)
    if user is None:
        _login_limiter.record_failure(key)
        logger.info("Failed login attempt for %r", identifier)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=INVALID_CREDENTIALS,
            headers={"WWW-Authenticate": "Bearer"},
        )

    _login_limiter.reset(key)
    await auth_service.record_successful_login(db, user)
    issued = security.create_access_token(
        user_id=user.id, is_admin=user.is_admin, settings=settings
    )
    return TokenOut(
        access_token=issued.token,
        expires_in=issued.expires_in,
        expires_at=issued.expires_at,
        user=UserOut.model_validate(user),
    )


@router.post(
    "/register",
    response_model=UserOut,
    status_code=status.HTTP_201_CREATED,
    summary="Create an account",
    responses={409: {"description": "Email or username already in use"}},
)
async def register(
    payload: UserCreate,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    """Register a new account.

    Returns the created user but no token: the client logs in afterwards, so
    there is exactly one code path that issues credentials. The first account
    created on a fresh database becomes the administrator.
    """
    key = _client_key(request)
    _enforce_limit(_registration_limiter, key)
    try:
        return await auth_service.register_user(db, payload)
    except auth_service.AuthError as exc:
        # A duplicate-email answer does reveal that an address is registered.
        # That is the accepted trade: the alternative (pretend to succeed, send
        # a confirmation email) needs mail delivery this app does not have, and
        # a signup form that silently no-ops is worse for real users.
        _registration_limiter.record_failure(key)
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post("/login", response_model=TokenOut, summary="Log in with JSON")
async def login(
    payload: LoginRequest,
    request: Request,
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenOut:
    """Exchange an email-or-username and password for an access token."""
    return await _issue_token(db, request, payload.identifier, payload.password, settings)


@router.post(
    "/token",
    response_model=TokenOut,
    summary="Log in with an OAuth2 password form",
    include_in_schema=True,
)
async def login_for_access_token(
    request: Request,
    form: Annotated[OAuth2PasswordRequestForm, Depends()],
    db: Annotated[AsyncSession, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> TokenOut:
    """OAuth2-compatible login, for `/docs` and generated clients.

    The spec calls the field `username`; here it accepts an email address too.
    """
    return await _issue_token(db, request, form.username, form.password, settings)


@router.get("/me", response_model=UserOut, summary="Who the current token belongs to")
async def read_current_user(user: CurrentUser) -> User:
    """Return the authenticated account.

    Doubles as the client's token check on page load: 200 means the stored
    token is still good, 401 means show the login form.
    """
    return user


@router.post("/logout", response_model=ActionResult, summary="Revoke the current token")
async def logout(
    user: CurrentUser,
    claims: TokenClaimsDep,
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ActionResult:
    """Add this token to the denylist so it stops working immediately.

    The client should still discard its copy — that is what ends the session in
    the browser. This exists because discarding is not sufficient for a token
    that has already been copied elsewhere: without a server-side record, a
    stolen token stays valid until it expires.
    """
    await auth_service.revoke_token(
        db, jti=claims.jti, user_id=user.id, expires_at=claims.expires_at
    )
    # Cheap housekeeping while we are already writing to the table: rows for
    # tokens that have expired can no longer change any decision.
    purged = await auth_service.purge_expired_revocations(db)
    if purged:
        logger.debug("Purged %d expired token revocations", purged)
    return ActionResult(detail="Logged out")
