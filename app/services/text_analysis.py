"""Cheap, dependency-free text primitives shared by the persona services.

Everything here runs on every chat turn, so it has to be fast and allocation-light.
These are heuristics: they only ever *hint* to the model, they never decide for it.
"""
from __future__ import annotations

import re
from collections.abc import Collection, Iterable

_WORD_RE = re.compile(r"[a-zà-ÿ0-9']+", re.IGNORECASE)
_ALPHA_RE = re.compile(r"[a-zà-ÿ]", re.IGNORECASE)
_ELONGATED_RE = re.compile(r"([a-zà-ÿ])\1{2,}", re.IGNORECASE)

# Coarse on purpose — we only ever ask "is there an emoji in here at all".
_EMOJI_RE = re.compile(
    "["
    "\U0001f000-\U0001faff"  # pictographs, emoticons, transport, symbols
    "☀-➿"  # misc symbols + dingbats
    "⬀-⯿"  # arrows / geometric extras
    "️"  # variation selector-16 (emoji presentation)
    "]"
)

STOPWORDS = frozenset(
    """
    a about after all also am an and any are aren't as at back be because been before
    being but by can can't cause come could couldn't did didn't do does doesn't doing
    don't down each even ever every for from get gets getting go going good got had
    hadn't has hasn't have haven't having he her here hers him his how i i'd i'll i'm
    i've if in into is isn't it it's its just know like ll made make many may me might
    more most much must my never new no nor not now of off on once one only or other
    our out over own really re said same say see she should shouldn't so some still
    such take than that that's the their them then there these they thing things this
    those though through to too under until up us use very want was wasn't way we well
    were weren't what what's when where which while who whom why will with won't would
    wouldn't yeah yes yet you you're your yours
    """.split()
)

# Interjections and fillers that read as *voice* rather than *topic*.
CHAT_MARKERS = frozenset(
    """
    lol lmao lmfao haha hahaha hehe ngl fr tbh idk imo omg omfg wtf ugh oof yikes bruh
    dude nah yep yup nope hmm hm huh eh oh ah aw aww ok okay okok wait waaait bet
    literally honestly obviously anyway anyways damn deadass sksk pls plz thx ty
    """.split()
)


# Authors list a persona's verbal tics the way people naturally do: in quotes
# ("uses 'lol', 'ngl'") or in a parenthesised aside ("(koselig, uff da)"). Quoted
# runs must be a single token so an apostrophe in "she's joking" can't open one.
_QUOTED_RE = re.compile(r"'([^'\s]{1,20})'|\"([^\"\s]{1,20})\"|\(([^)]{1,60})\)")
_MAX_LISTED_TERMS = 6


def words(text: str) -> list[str]:
    """Lowercased word tokens."""
    return _WORD_RE.findall(text.lower())


def listed_terms(text: str) -> list[str]:
    """Words the author called out in quotes or parentheses.

    Prose asides get filtered by length: a genuine tic list is a handful of short
    terms, so anything longer is left alone.
    """
    found: list[str] = []
    for match in _QUOTED_RE.finditer(text):
        fragment = next(group for group in match.groups() if group is not None)
        tokens = words(fragment)
        if tokens and len(tokens) <= _MAX_LISTED_TERMS:
            found.extend(tokens)
    return found


def word_count(text: str) -> int:
    return len(_WORD_RE.findall(text))


def content_words(text: str) -> list[str]:
    """Topic-bearing words: no stopwords, no fillers, nothing tiny."""
    return [
        w
        for w in words(text)
        if len(w) > 3 and w not in STOPWORDS and w not in CHAT_MARKERS
    ]


def has_emoji(text: str) -> bool:
    return _EMOJI_RE.search(text) is not None


def starts_lowercase(text: str) -> bool:
    match = _ALPHA_RE.search(text)
    return match is not None and match.group(0).islower()


def ends_with_terminal_punctuation(text: str) -> bool:
    stripped = text.rstrip()
    return bool(stripped) and stripped[-1] in ".!?"


def is_question(text: str) -> bool:
    if "?" in text:
        return True
    first = words(text)[:1]
    return bool(first) and first[0] in {
        "what", "why", "how", "when", "where", "who", "which", "is", "are", "do",
        "did", "does", "can", "could", "would", "will", "should", "have", "has",
        "any", "was", "were",
    }


def intensity(text: str) -> int:
    """Rough excitement score: shouting, elongation, emoji, exclamation marks."""
    score = min(text.count("!"), 3)
    score += sum(1 for w in _WORD_RE.findall(text) if len(w) > 2 and w.isupper())
    score += len(_ELONGATED_RE.findall(text))
    score += 1 if has_emoji(text) else 0
    return score


def overlap(text: str, terms: Collection[str]) -> int:
    """How many of `terms` show up in `text` — used for relevance ranking."""
    if not terms:
        return 0
    present = set(words(text))
    return sum(1 for term in terms if any(t in present for t in words(term)))


def dedupe(items: Iterable[str]) -> list[str]:
    """Order-preserving, case-insensitive dedupe of stripped strings."""
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        cleaned = " ".join(item.split())
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            out.append(cleaned)
    return out
