"""Conversation memory: sliding window, summarization, fact extraction, nudge."""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation import Conversation
from app.models.message import Message
from app.models.user_fact import UserFact
from app.services.llm_client import LLMClient

logger = logging.getLogger(__name__)

SLIDING_WINDOW = 20  # messages sent verbatim as chat history
SUMMARIZE_THRESHOLD = 30  # summarize once a conversation exceeds this
FACT_EXTRACTION_EVERY = 6  # extract facts after every N user messages
NUDGE_AFTER = 3  # persona replies without a "?" before nudging

SUMMARIZER_SYSTEM = (
    "You maintain a short running summary of a text conversation between a user "
    "and a persona. Keep it under 200 words, factual, third person. Preserve "
    "important details (names, plans, events, feelings)."
)

FACT_EXTRACTOR_SYSTEM = (
    "You extract lasting facts about the human user from chat messages. "
    "Respond ONLY with a JSON array of short strings. Return [] if there is "
    "nothing new and lasting."
)


class HasRoleContent(Protocol):
    role: str
    content: str


def needs_question_nudge(messages: Sequence[HasRoleContent]) -> bool:
    """True if the persona hasn't asked a question in >= NUDGE_AFTER replies."""
    count = 0
    for msg in messages:
        if msg.role != "persona":
            continue
        if "?" in msg.content:
            count = 0
        else:
            count += 1
    return count >= NUDGE_AFTER


async def load_recent_messages(
    db: AsyncSession, conversation_id: str, limit: int = SLIDING_WINDOW
) -> list[Message]:
    """The last `limit` messages in chronological order."""
    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.id.desc())
        .limit(limit)
    )
    return list(reversed(result.scalars().all()))


async def maybe_summarize(
    db: AsyncSession, llm: LLMClient, conversation: Conversation
) -> bool:
    """Fold messages older than the sliding window into the running summary.

    Returns True if a summarization happened.
    """
    total = await db.scalar(
        select(func.count(Message.id)).where(
            Message.conversation_id == conversation.id
        )
    )
    if total is None or total <= SUMMARIZE_THRESHOLD:
        return False

    cutoff = total - SLIDING_WINDOW  # everything before this index leaves the window
    already = conversation.summarized_upto or 0
    if cutoff <= already:
        return False

    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation.id)
        .order_by(Message.id)
        .offset(already)
        .limit(cutoff - already)
    )
    to_fold = result.scalars().all()
    if not to_fold:
        return False

    transcript = "\n".join(
        f"{'User' if m.role == 'user' else 'Persona'}: {m.content}" for m in to_fold
    )
    current = conversation.summary or "(no summary yet)"
    prompt = (
        f"Current running summary:\n{current}\n\n"
        f"New messages to merge in:\n{transcript}\n\n"
        "Update the running summary with these new messages. Reply with the "
        "updated summary only."
    )
    try:
        summary = await llm.complete(
            system=SUMMARIZER_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=500,
        )
    except Exception:
        logger.exception("Summarization failed for conversation %s", conversation.id)
        return False

    conversation.summary = summary.strip()
    conversation.summarized_upto = cutoff
    await db.commit()
    return True


async def maybe_extract_facts(
    db: AsyncSession, llm: LLMClient, conversation: Conversation
) -> list[str]:
    """After every FACT_EXTRACTION_EVERY user messages, extract new user facts.

    Returns the list of newly stored facts.
    """
    user_count = await db.scalar(
        select(func.count(Message.id)).where(
            Message.conversation_id == conversation.id, Message.role == "user"
        )
    )
    if not user_count or user_count % FACT_EXTRACTION_EVERY != 0:
        return []

    result = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation.id, Message.role == "user")
        .order_by(Message.id.desc())
        .limit(FACT_EXTRACTION_EVERY)
    )
    recent_user_messages = list(reversed(result.scalars().all()))

    existing_result = await db.execute(
        select(UserFact).where(UserFact.conversation_id == conversation.id)
    )
    existing = [f.fact for f in existing_result.scalars().all()]

    prompt = (
        "Known facts so far:\n"
        + ("\n".join(f"- {f}" for f in existing) if existing else "(none)")
        + "\n\nRecent user messages:\n"
        + "\n".join(f"- {m.content}" for m in recent_user_messages)
        + "\n\nExtract NEW lasting facts about the user (name, job, events, "
        "preferences, relationships) as a JSON array of short strings. Do not "
        "repeat known facts. Return [] if none."
    )
    try:
        raw = await llm.complete(
            system=FACT_EXTRACTOR_SYSTEM,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=400,
        )
    except Exception:
        logger.exception("Fact extraction failed for conversation %s", conversation.id)
        return []

    facts = _parse_json_string_list(raw)
    existing_lower = {f.lower() for f in existing}
    new_facts = []
    for fact in facts:
        fact = fact.strip()
        if fact and fact.lower() not in existing_lower:
            existing_lower.add(fact.lower())
            new_facts.append(fact)
            db.add(UserFact(conversation_id=conversation.id, fact=fact))
    if new_facts:
        await db.commit()
    return new_facts


def _parse_json_string_list(raw: str) -> list[str]:
    """Tolerant parse of an LLM reply that should contain a JSON string array."""
    candidates = [raw.strip()]
    match = re.search(r"\[.*\]", raw, re.DOTALL)
    if match:
        candidates.append(match.group(0))
    for candidate in candidates:
        try:
            data = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(data, list):
            return [str(item) for item in data if isinstance(item, (str, int, float))]
    logger.warning("Could not parse fact-extraction reply: %r", raw[:200])
    return []
