from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class RevokedToken(Base):
    """One access token that has been logged out before its own expiry.

    JWTs are self-contained, so "logout" cannot mean "the server forgets the
    session" — the signature stays valid until `exp`. Dropping the token client
    side is enough for an honest client, but not for a token already copied off
    the machine. This table is the server-side half: `get_current_user` rejects
    any token whose `jti` appears here.

    Rows are only interesting until the token would have expired anyway, so
    logout also purges everything past `expires_at`. The table therefore stays
    proportional to tokens-revoked-while-still-valid, not to logins ever.
    """

    __tablename__ = "revoked_tokens"

    # The token's own `jti` claim — unguessable and unique per token, so it
    # identifies the token without storing the token itself. A leaked dump of
    # this table grants nothing.
    jti: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # The revoked token's `exp`: after this instant the row is dead weight,
    # because the token fails validation on its own.
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, index=True
    )
    revoked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
