"""Guards the seeded cast: every persona must be valid, and audibly its own.

Six personas that all measure the same are one persona with six names — the
prompt only carries the difference if the fingerprint does.
"""
import pytest

from app.schemas.persona import PersonaCreate
from app.services.persona_voice import profile_voice
from scripts.seed import SEED_PERSONAS


def fingerprint(spec: dict):
    return profile_voice(tuple(spec["sample_messages"]), spec["speaking_style"])


@pytest.mark.parametrize("spec", SEED_PERSONAS, ids=lambda s: s["name"])
def test_seed_persona_would_be_accepted_by_the_api(spec):
    PersonaCreate(**spec)


@pytest.mark.parametrize("spec", SEED_PERSONAS, ids=lambda s: s["name"])
def test_seed_persona_has_a_usable_voice(spec):
    profile = fingerprint(spec)
    assert not profile.is_empty
    assert profile.median_words >= 1
    # Every persona should give the model at least one word that is theirs.
    assert profile.signature_words, f"{spec['name']} has no signature words"


def test_seed_persona_names_are_unique():
    names = [spec["name"] for spec in SEED_PERSONAS]
    assert len(names) == len(set(names))


def test_seed_personas_are_measurably_different():
    shapes = {
        (
            p.median_words,
            round(p.lowercase_start_ratio, 1),
            round(p.terminal_punctuation_ratio, 1),
            round(p.emoji_ratio, 1),
        )
        for p in map(fingerprint, SEED_PERSONAS)
    }
    assert len(shapes) == len(SEED_PERSONAS)


def test_cast_spans_the_length_and_formality_range():
    profiles = [fingerprint(spec) for spec in SEED_PERSONAS]
    lengths = [p.median_words for p in profiles]
    assert min(lengths) <= 4 and max(lengths) >= 12  # clipped through expansive
    # At least one persona writes properly and at least one doesn't.
    assert any(p.terminal_punctuation_ratio >= 0.9 for p in profiles)
    assert any(p.terminal_punctuation_ratio <= 0.1 for p in profiles)
    assert any(p.emoji_ratio == 0 for p in profiles)
    assert any(p.emoji_ratio > 0 for p in profiles)
