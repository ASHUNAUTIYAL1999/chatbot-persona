from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import Boolean, DateTime, String
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.conversation import Conversation


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class User(Base):
    """A registered account.

    `email` and `username` are both stored lower-cased (the schema layer
    normalises them), which is what makes the unique indexes case-insensitive
    on SQLite and Postgres alike without a functional index. Signing up as
    "Maya" when "maya" exists is a duplicate, not a second account.

    The plaintext password is never stored and never logged — only the bcrypt
    digest in `hashed_password`, which includes its own per-user salt.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    # 320 = 64-char local part + "@" + 255-char domain, the RFC 5321 ceiling.
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True, nullable=False)
    username: Mapped[str] = mapped_column(
        String(50), unique=True, index=True, nullable=False
    )
    # bcrypt digests are 60 chars; the extra room is for migrating to another
    # algorithm later without a schema change.
    hashed_password: Mapped[str] = mapped_column(String(128), nullable=False)

    # Deactivating beats deleting: it revokes access on the next request while
    # leaving the user's conversations intact and attributable.
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    conversations: Mapped[list[Conversation]] = relationship(
        back_populates="user",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:  # pragma: no cover — debugging aid
        return f"<User id={self.id} username={self.username!r}>"
