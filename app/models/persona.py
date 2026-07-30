from __future__ import annotations

from datetime import datetime, timezone
from typing import TYPE_CHECKING
from uuid import uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

if TYPE_CHECKING:
    from app.models.conversation import Conversation


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Persona(Base):
    __tablename__ = "personas"

    id: Mapped[str] = mapped_column(
        String(36), primary_key=True, default=lambda: str(uuid4())
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    background: Mapped[str] = mapped_column(Text, default="")

    personality_traits: Mapped[list] = mapped_column(JSON, default=list)
    speaking_style: Mapped[str] = mapped_column(Text, default="")
    typical_length: Mapped[str] = mapped_column(String(80), default="short, 1-2 sentences")

    interests: Mapped[list] = mapped_column(JSON, default=list)
    opinions: Mapped[dict] = mapped_column(JSON, default=dict)

    # Real example messages — the most important field for voice matching.
    sample_messages: Mapped[list] = mapped_column(JSON, default=list)

    conversation_habits: Mapped[str] = mapped_column(Text, default="")
    languages: Mapped[str] = mapped_column(String(120), default="English")

    # Personas are a library every signed-in user can read and chat with; only
    # their author (or an admin) can edit or delete one. Null means nobody owns
    # it — the seeded cast — so those are admin-only to change, which is what
    # stops one user's cleanup from cascading away another user's chats.
    created_by: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    conversations: Mapped[list[Conversation]] = relationship(
        back_populates="persona",
        cascade="all, delete-orphan",
        lazy="selectin",
    )

    @property
    def conversation_count(self) -> int:
        """How many conversations a delete would take with it.

        Free to read — `conversations` is selectin-loaded — and surfaced on
        `PersonaOut` so a delete confirmation can state what is actually at stake
        instead of a generic "are you sure?".
        """
        return len(self.conversations)
