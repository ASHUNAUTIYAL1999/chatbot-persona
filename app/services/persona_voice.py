"""Derives a measurable voice fingerprint from a persona's own sample messages.

``speaking_style`` is prose a human wrote about the persona; it's vague and easy
for a model to drift away from. The fingerprint is the same information as
*numbers taken from the samples themselves* — "median 7 words", "6 of 7 start
lowercase" — which gives the model a target it can actually hit and check itself
against. It is computed from immutable persona data, so it is cached and stays
inside the cacheable half of the system prompt.
"""
from __future__ import annotations

import statistics
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from functools import lru_cache

from app.services.text_analysis import (
    CHAT_MARKERS,
    STOPWORDS,
    ends_with_terminal_punctuation,
    has_emoji,
    listed_terms,
    overlap,
    starts_lowercase,
    word_count,
    words,
)

MAX_SIGNATURE_WORDS = 8


@dataclass(frozen=True)
class VoiceProfile:
    """Measurable properties of how this persona actually writes."""

    median_words: int
    lowercase_start_ratio: float
    terminal_punctuation_ratio: float
    emoji_ratio: float
    signature_words: tuple[str, ...]
    sample_count: int

    @property
    def is_empty(self) -> bool:
        return self.sample_count == 0


_EMPTY = VoiceProfile(0, 0.0, 0.0, 0.0, (), 0)


@lru_cache(maxsize=256)
def profile_voice(samples: tuple[str, ...], speaking_style: str = "") -> VoiceProfile:
    """Measure a persona's voice. `samples` is a tuple so the result can cache.

    `speaking_style` is optional and only used to find declared tics; the
    measurements come from the samples alone.
    """
    clean = [s for s in samples if s and s.strip()]
    if not clean:
        return _EMPTY

    counts = [word_count(s) for s in clean]
    total = len(clean)
    return VoiceProfile(
        median_words=max(1, round(statistics.median(counts))),
        lowercase_start_ratio=sum(starts_lowercase(s) for s in clean) / total,
        terminal_punctuation_ratio=sum(
            ends_with_terminal_punctuation(s) for s in clean
        )
        / total,
        emoji_ratio=sum(has_emoji(s) for s in clean) / total,
        signature_words=_signature_words(clean, speaking_style),
        sample_count=total,
    )


def _signature_words(samples: Sequence[str], speaking_style: str) -> tuple[str, ...]:
    """Words that read as this persona's verbal tics rather than their topics.

    Three sources, strongest first:

    1. **Declared and demonstrated** — tics the author listed in `speaking_style`
       that the persona actually uses in a sample. This is the only source that
       catches non-English markers ("wallahi", "koselig") and longer slang
       ("bestie"), and requiring a sample means a claim the samples don't back up
       is quietly dropped rather than fed to the model as fact.
    2. Known English chat markers found in the samples.
    3. Short non-topic words the persona repeats. Long words are excluded — those
       are almost always subject matter ("illustration", "coffee"), not voice.
    """
    vocabulary = {token for sample in samples for token in words(sample)}
    declared = [
        term
        for term in dict.fromkeys(listed_terms(speaking_style))
        if term in vocabulary and term not in STOPWORDS
    ]

    marker_hits: Counter[str] = Counter()
    repeats: Counter[str] = Counter()
    for sample in samples:
        for token in set(words(sample)):
            if token in declared:
                continue
            if token in CHAT_MARKERS:
                marker_hits[token] += 1
            elif len(token) <= 5 and token not in STOPWORDS:
                repeats[token] += 1

    picked = declared
    picked += [w for w, _ in marker_hits.most_common()]
    picked += [w for w, count in repeats.most_common() if count >= 2]
    return tuple(picked[:MAX_SIGNATURE_WORDS])


def describe_voice(profile: VoiceProfile) -> list[str]:
    """Render the fingerprint as instructions the model can follow literally."""
    if profile.is_empty:
        return []

    lines = [
        f"Median message length: {profile.median_words} words. Most replies should "
        f"land near that — going much over reads as someone else typing."
    ]

    if profile.lowercase_start_ratio >= 0.7:
        lines.append("You almost always start a message in lowercase.")
    elif profile.lowercase_start_ratio <= 0.3:
        lines.append("You start messages with a capital letter.")
    else:
        lines.append(
            "You're inconsistent about capitalising the first word. Stay inconsistent."
        )

    if profile.terminal_punctuation_ratio <= 0.3:
        lines.append("You usually leave the end of a message unpunctuated.")
    elif profile.terminal_punctuation_ratio >= 0.7:
        lines.append("You punctuate the ends of your messages.")

    if profile.emoji_ratio == 0:
        lines.append("You don't use emoji.")
    elif profile.emoji_ratio <= 0.4:
        lines.append("You use emoji sparingly — roughly one message in three, not every one.")
    else:
        lines.append("Emoji are part of how you talk.")

    if profile.signature_words:
        lines.append(
            "Words that are recognisably yours: "
            + ", ".join(profile.signature_words)
            + ". Use them because they're yours, not on a schedule."
        )
    return lines


def rank_by_relevance(items: Sequence[str], context: Collection[str]) -> list[str]:
    """Order `items` by how much they overlap with the live conversation terms.

    Ties keep their original order, so with no context this is the identity —
    which matters, because the persona's own ordering is meaningful.
    """
    if not context:
        return list(items)
    scored = sorted(
        enumerate(items), key=lambda pair: (-overlap(pair[1], context), pair[0])
    )
    return [item for _, item in scored]


def relevant_to(items: Sequence[str], context: Collection[str], limit: int = 3) -> list[str]:
    """The items that genuinely touch the current conversation — possibly none."""
    if not context:
        return []
    hits = [item for item in items if overlap(item, context)]
    return hits[:limit]
