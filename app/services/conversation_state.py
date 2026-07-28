"""Reads the live conversation and turns it into signals the persona adapts to.

The persona row says who the character *is*; these signals say what's happening
*right now* — how the user is writing this minute, what they just did, which
threads are live, and which of the persona's own habits are wearing thin. They
are recomputed every turn and land in the volatile half of the system prompt.

Everything is heuristic and intentionally conservative: a signal that isn't
confidently detected is simply left out rather than guessed at, because a wrong
hint is worse than no hint.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass

from app.models.persona import Persona
from app.services.memory import HasRoleContent, needs_question_nudge
from app.services.persona_voice import profile_voice, relevant_to
from app.services.text_analysis import (
    CHAT_MARKERS,
    content_words,
    has_emoji,
    intensity,
    is_question,
    starts_lowercase,
    word_count,
    words,
)

# How far back each signal looks. Short windows keep the persona responsive to a
# shift in mood instead of averaging it away.
STYLE_WINDOW = 5  # user messages used to read their register
TOPIC_WINDOW = 8  # messages scanned for live threads
HABIT_WINDOW = 8  # persona messages scanned for self-repetition
OPENER_WINDOW = 3  # persona messages whose opening words are off-limits
OVERUSE_THRESHOLD = 3  # times a tic can appear in HABIT_WINDOW before it's flagged

CLIPPED_MAX_WORDS = 6
CASUAL_MAX_WORDS = 22

_VENTING = (
    "ugh", "exhausted", "so tired", "i hate", "hate that", "annoyed", "annoying",
    "stressed", "stressing", "overwhelmed", "cant deal", "can't deal", "worst",
    "awful", "fed up", "burnt out", "burned out", "miserable", "gutted", "sucks",
)
_NEWS = (
    "guess what", "i got", "we got", "finally", "i passed", "i won", "big news",
    "i'm moving", "im moving", "i quit", "turns out", "it happened", "i did it",
)
_PLANNING = (
    "should we", "wanna", "want to grab", "let's", "lets ", "are you free",
    "this weekend", "tomorrow", "tonight", "next week", "meet up", "come over",
)
_GREETING = (
    "hey", "hi", "hello", "yo", "morning", "sup", "what's up", "whats up",
    "howdy", "oi", "ola", "olá", "hiya",
)
_PERSONAL = (
    "i feel", "i felt", "scared", "anxious", "anxiety", "lonely", "miss you",
    "miss him", "miss her", "died", "passed away", "broke up", "divorce",
    "therapy", "depressed", "cried", "crying", "proud of", "in love",
)


@dataclass(frozen=True)
class ConversationSignals:
    """What the persona should notice about this exact moment."""

    turn: int
    is_opening: bool
    register: str  # "clipped" | "casual" | "expansive"
    energy: str  # "low" | "steady" | "high"
    user_uses_emoji: bool
    user_lowercase: bool
    intent: str  # see _read_intent
    depth: str  # "surface" | "personal"
    open_question: bool  # they asked something that needs answering
    should_ask_question: bool  # persona has gone quiet on curiosity
    question_pressure: bool  # persona has been asking back-to-back
    live_topics: tuple[str, ...] = ()
    recent_openers: tuple[str, ...] = ()
    overused_phrases: tuple[str, ...] = ()
    relevant_interests: tuple[str, ...] = ()
    relevant_opinions: tuple[str, ...] = ()


def read_conversation(
    history: Sequence[HasRoleContent],
    user_text: str,
    persona: Persona,
) -> ConversationSignals:
    """Derive this turn's signals from the sliding window plus the new message."""
    user_msgs = [m.content for m in history if m.role == "user"]
    persona_msgs = [m.content for m in history if m.role == "persona"]
    recent = [m.content for m in history[-TOPIC_WINDOW:]] + [user_text]

    topics = _live_topics(recent)
    question_pressure = _asked_in_a_row(persona_msgs, 2)
    return ConversationSignals(
        turn=len(history) // 2 + 1,
        is_opening=not persona_msgs,
        register=_read_register(user_msgs + [user_text]),
        energy=_read_energy(user_text),
        user_uses_emoji=has_emoji(user_text),
        user_lowercase=starts_lowercase(user_text),
        intent=_read_intent(user_text),
        depth="personal" if _mentions(recent, _PERSONAL) else "surface",
        open_question=is_question(user_text),
        should_ask_question=needs_question_nudge(history) and not question_pressure,
        question_pressure=question_pressure,
        live_topics=topics,
        recent_openers=_recent_openers(persona_msgs),
        overused_phrases=_overused_phrases(persona, persona_msgs),
        relevant_interests=tuple(relevant_to(list(persona.interests or []), topics)),
        relevant_opinions=_relevant_opinions(persona, topics),
    )


def _read_register(user_messages: Sequence[str]) -> str:
    """How much the user is typing — the persona should mirror it."""
    window = [m for m in user_messages[-STYLE_WINDOW:] if m.strip()]
    if not window:
        return "casual"
    mean_words = sum(word_count(m) for m in window) / len(window)
    if mean_words <= CLIPPED_MAX_WORDS:
        return "clipped"
    if mean_words <= CASUAL_MAX_WORDS:
        return "casual"
    return "expansive"


def _read_energy(user_text: str) -> str:
    score = intensity(user_text)
    if score >= 2:
        return "high"
    if score == 0 and word_count(user_text) <= 3:
        return "low"
    return "steady"


def _read_intent(user_text: str) -> str:
    """What the user is *doing*, not just what they said.

    Checked most-specific first: someone venting in the form of a question is
    venting, and answering the literal question would miss the point.
    """
    lowered = user_text.lower()
    if any(marker in lowered for marker in _VENTING):
        return "venting"
    if any(marker in lowered for marker in _NEWS):
        return "news"
    if any(marker in lowered for marker in _PLANNING):
        return "planning"
    if is_question(user_text):
        return "question"
    if word_count(user_text) <= 4 and any(
        lowered.startswith(g) for g in _GREETING
    ):
        return "greeting"
    return "continuing"


def _mentions(messages: Sequence[str], markers: Sequence[str]) -> bool:
    return any(marker in m.lower() for m in messages for marker in markers)


def _live_topics(recent: Sequence[str]) -> tuple[str, ...]:
    """Content words the conversation keeps returning to.

    Counting distinct messages rather than raw occurrences means one rambling
    message can't invent a topic on its own.
    """
    counter: Counter[str] = Counter()
    for message in recent:
        counter.update(set(content_words(message)))
    return tuple(word for word, count in counter.most_common(6) if count >= 2)[:4]


def _recent_openers(persona_messages: Sequence[str]) -> tuple[str, ...]:
    """The first couple of words of the persona's last few replies.

    Repeating an opener is the single most obvious tell that a reply was
    generated rather than written, so these get explicitly banned for a turn.
    """
    openers = []
    for message in persona_messages[-OPENER_WINDOW:]:
        tokens = words(message)[:2]
        if tokens:
            openers.append(" ".join(tokens))
    return tuple(dict.fromkeys(openers))


def _overused_phrases(persona: Persona, persona_messages: Sequence[str]) -> tuple[str, ...]:
    """Verbal tics the persona has leaned on too hard lately.

    A catchphrase is characterful the first time and grating the fourth, so the
    persona's own signature words are tracked and rationed.
    """
    profile = profile_voice(
        tuple(persona.sample_messages or ()), persona.speaking_style or ""
    )
    tics = set(profile.signature_words)
    tics |= CHAT_MARKERS
    counter: Counter[str] = Counter()
    for message in persona_messages[-HABIT_WINDOW:]:
        counter.update(token for token in words(message) if token in tics)
    return tuple(
        word for word, count in counter.most_common(3) if count >= OVERUSE_THRESHOLD
    )


def _relevant_opinions(persona: Persona, topics: Sequence[str]) -> tuple[str, ...]:
    """Opinions the persona holds that the conversation has actually wandered into."""
    rendered = [f"{topic} ({stance})" for topic, stance in (persona.opinions or {}).items()]
    return tuple(relevant_to(rendered, topics, limit=2))


def _asked_in_a_row(persona_messages: Sequence[str], count: int) -> bool:
    tail = persona_messages[-count:]
    return len(tail) == count and all("?" in m for m in tail)
