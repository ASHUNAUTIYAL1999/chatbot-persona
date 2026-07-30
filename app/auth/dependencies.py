"""FastAPI dependencies that turn a bearer token into a `User`.

This is the single choke point for authentication. A route becomes protected by
naming `CurrentUser` (or `AdminUser`) in its signature — there is no separate
middleware to keep in sync with the router list, and no way to protect a route
"partially". Anything reachable without one of these dependencies is public on
purpose.

Every rejection here answers with 401 plus `WWW-Authenticate: Bearer`, which is
what tells a client to re-authenticate rather than to give up. 403 is reserved
for "you are authenticated and still not allowed", which no amount of
re-logging-in will fix.
"""
from __future__ import annotations

import logging
from typing import Annotated

from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.security import ExpiredTokenError, TokenClaims, TokenError, decode_access_token
from app.database import get_db
from app.models.user import User
from app.services import auth_service

logger = logging.getLogger(__name__)

# auto_error=False so a missing header lands in our handler with the same body
# shape as every other auth failure, instead of FastAPI's bare "Not
# authenticated". tokenUrl points at the form endpoint, which is what makes the
# Authorize button work in /docs.
oauth2_scheme = OAuth2PasswordBearer(tokenUrl="/auth/token", auto_error=False)

CREDENTIALS_HEADER = {"WWW-Authenticate": "Bearer"}


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers=CREDENTIALS_HEADER,
    )


async def get_token_claims(
    token: Annotated[str | None, Depends(oauth2_scheme)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> TokenClaims:
    """Validate the bearer token's signature, claims and revocation status.

    Split out from `get_current_user` because logout needs the token's `jti` and
    `exp` to write the denylist row, and re-decoding the token there would mean
    two places deciding what a valid token is.
    """
    if not token:
        raise _unauthorized("Not authenticated")

    try:
        claims = decode_access_token(token)
    except ExpiredTokenError as exc:
        # Worth distinguishing: the client should retry after logging in again,
        # not treat this as a permanent failure.
        raise _unauthorized(exc.detail) from exc
    except TokenError as exc:
        raise _unauthorized(exc.detail) from exc

    if await auth_service.is_token_revoked(db, claims.jti):
        raise _unauthorized("Token has been revoked")

    return claims


async def get_current_user(
    claims: Annotated[TokenClaims, Depends(get_token_claims)],
    db: Annotated[AsyncSession, Depends(get_db)],
) -> User:
    """Load the account the token names, refusing deleted or disabled ones.

    A valid signature is not sufficient: the row is re-read on every request so
    that deleting or deactivating an account takes effect immediately rather
    than whenever its outstanding tokens happen to expire.
    """
    user = await auth_service.get_user_by_id(db, claims.user_id)
    if user is None:
        # Signed by us, but the subject is gone.
        logger.warning("Valid token for unknown user id %s", claims.user_id)
        raise _unauthorized("Could not validate credentials")
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This account has been deactivated",
        )
    return user


async def require_admin(
    user: Annotated[User, Depends(get_current_user)],
) -> User:
    """Gate an endpoint on the admin flag from the database, not the token.

    Reading `user.is_admin` rather than the token's `adm` claim means revoking
    someone's admin rights is effective on their next request.
    """
    if not user.is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action requires administrator privileges",
        )
    return user


# Readable aliases for route signatures: `user: CurrentUser` reads as a
# requirement rather than as plumbing.
CurrentUser = Annotated[User, Depends(get_current_user)]
AdminUser = Annotated[User, Depends(require_admin)]
TokenClaimsDep = Annotated[TokenClaims, Depends(get_token_claims)]
