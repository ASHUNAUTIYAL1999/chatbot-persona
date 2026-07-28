"""Orchestrates a single chat turn: prompt build, SSE stream, persistence."""
from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.persona import Persona
from app.models.user_fact import UserFact
from app.services import memory
from app.services.conversation_state import read_conversation
from app.services.llm_client import ChatMessage, LLMClient
from app.services.prompt_builder import build_system_blocks

logger = logging.getLogger(__name__)

IN_CHARACTER_FALLBACK = "ugh my phone is acting up, say that again?"

# Keep strong references to fire-and-forget maintenance tasks (and let tests
# await them deterministically).
BACKGROUND_TASKS: set[asyncio.Task] = set()


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data)}\n\n"


class ChatService:
    def __init__(
        self,
        llm: LLMClient,
        session_factory: Callable[[], AsyncSession],
    ) -> None:
        self.llm = llm
        self.session_factory = session_factory

    async def stream_turn(
        self, db: AsyncSession, conversation: Conversation, user_text: str
    ) -> AsyncIterator[str]:
        """Run one chat turn, yielding SSE-formatted events."""
        settings = get_settings()
        persona = await db.get(Persona, conversation.persona_id)
        if persona is None:  # pragma: no cover — FK guarantees this in practice
            yield _sse({"type": "error", "detail": "persona not found"})
            return

        # 1. Load memory: sliding window, facts, summary
        history = await memory.load_recent_messages(db, conversation.id)
        facts_result = await db.execute(
            select(UserFact).where(UserFact.conversation_id == conversation.id)
        )
        facts = [f.fact for f in facts_result.scalars().all()]

        # 2. Read the live conversation, then build the prompt around it. The
        #    signals cover only this turn; the persona core behind them is stable
        #    and cacheable.
        signals = read_conversation(history, user_text, persona)
        system = build_system_blocks(
            persona, facts, conversation.summary, signals=signals
        )
        llm_messages = self._to_llm_messages(history, user_text)

        # 3. Persist the user message up front
        db.add(Message(conversation_id=conversation.id, role="user", content=user_text))
        await db.commit()

        # 4. Stream the reply, accumulating full text
        reply = ""
        try:
            async for token in self.llm.stream(
                system=system, messages=llm_messages, max_tokens=settings.llm_max_tokens
            ):
                reply += token
                yield _sse({"type": "token", "text": token})
        except Exception:
            logger.exception("LLM stream failed for conversation %s", conversation.id)
            if not reply:
                reply = IN_CHARACTER_FALLBACK
                yield _sse({"type": "token", "text": reply})

        # 5. Persist the persona reply
        db.add(Message(conversation_id=conversation.id, role="persona", content=reply))
        await db.commit()

        # 6. Fire-and-forget summarization / fact-extraction checks
        task = asyncio.create_task(self._run_maintenance(conversation.id))
        BACKGROUND_TASKS.add(task)
        task.add_done_callback(BACKGROUND_TASKS.discard)

        yield _sse({"type": "done"})

    @staticmethod
    def _to_llm_messages(history: list[Message], user_text: str) -> list[ChatMessage]:
        messages: list[ChatMessage] = [
            {"role": "assistant" if m.role == "persona" else "user", "content": m.content}
            for m in history
        ]
        messages.append({"role": "user", "content": user_text})
        # The API requires the first message to be from the user; the sliding
        # window can start mid-conversation on a persona reply.
        while messages and messages[0]["role"] == "assistant":
            messages.pop(0)
        return messages

    async def _run_maintenance(self, conversation_id: str) -> None:
        """Summarization + fact extraction in a fresh session (background task)."""
        try:
            async with self.session_factory() as db:
                conversation = await db.get(Conversation, conversation_id)
                if conversation is None:
                    return
                await memory.maybe_summarize(db, self.llm, conversation)
                await memory.maybe_extract_facts(db, self.llm, conversation)
        except Exception:
            logger.exception("Maintenance failed for conversation %s", conversation_id)
