from app.services.persona_voice import (
    describe_voice,
    profile_voice,
    rank_by_relevance,
    relevant_to,
)

LOWERCASE_SAMPLES = (
    "ngl that movie broke me a little lol",
    "waaait you did WHAT",
    "ok but consider: coffee first, decisions later",
    "omg no. no no. tell me everything",
    "lol im deceased 💀",
)

FORMAL_SAMPLES = (
    "I finished reviewing the proposal this afternoon.",
    "The numbers in section three do not reconcile.",
    "Let us revisit this at tomorrow's standup.",
)


def test_measures_length_and_capitalisation():
    profile = profile_voice(LOWERCASE_SAMPLES)
    assert 4 <= profile.median_words <= 8
    assert profile.lowercase_start_ratio > 0.7
    assert profile.sample_count == 5


def test_formal_persona_measured_differently():
    profile = profile_voice(FORMAL_SAMPLES)
    assert profile.lowercase_start_ratio == 0.0
    assert profile.terminal_punctuation_ratio == 1.0
    assert profile.emoji_ratio == 0.0


def test_signature_words_are_tics_not_topics():
    signature = profile_voice(LOWERCASE_SAMPLES).signature_words
    assert "lol" in signature
    assert "ngl" in signature
    # "decisions" is subject matter, not voice — long words are excluded.
    assert "decisions" not in signature


def test_declared_tics_are_picked_up_from_speaking_style():
    """Non-English and longer markers are only findable via the author's own list."""
    samples = (
        "wallahi i was going to sleep and then i just. did not",
        "ya3ni technically i am studying, spiritually i am on the balcony",
        "sorry that was so long habibi i have a lot of thoughts apparently",
    )
    style = "long run-on messages, drops in Arabic (ya3ni, habibi, wallahi)"

    signature = profile_voice(samples, style).signature_words
    assert signature[:3] == ("ya3ni", "habibi", "wallahi")


def test_declared_tics_must_appear_in_a_sample():
    """A claim the samples don't back up is dropped, not passed to the model as fact."""
    samples = ("hello there.", "quite so.", "indeed.")
    style = "uses 'innit' constantly"
    assert "innit" not in profile_voice(samples, style).signature_words


def test_prose_in_speaking_style_is_not_mistaken_for_a_tic_list():
    samples = ("I have thought about it.", "That is one way to do it.", "Uff da.")
    style = "complete sentences, no slang, leaves a thought unfinished (koselig, uff da)"

    signature = profile_voice(samples, style).signature_words
    assert "koselig" not in signature  # declared but never demonstrated
    assert "uff" in signature and "da" in signature
    assert "thought" not in signature  # prose, not a listed term


def test_describe_voice_renders_actionable_lines():
    lines = describe_voice(profile_voice(LOWERCASE_SAMPLES))
    joined = " ".join(lines)
    assert "Median message length" in joined
    assert "lowercase" in joined
    assert "lol" in joined


def test_empty_persona_has_nothing_to_say():
    profile = profile_voice(())
    assert profile.is_empty
    assert describe_voice(profile) == []


def test_rank_by_relevance_is_stable_without_context():
    items = ["indie games", "specialty coffee", "her cat Bicho"]
    assert rank_by_relevance(items, []) == items


def test_rank_by_relevance_promotes_matches():
    items = ["indie games", "specialty coffee", "her cat Bicho"]
    ranked = rank_by_relevance(items, ["coffee"])
    assert ranked[0] == "specialty coffee"
    # Non-matching items keep their original relative order.
    assert ranked[1:] == ["indie games", "her cat Bicho"]


def test_relevant_to_returns_only_real_hits():
    items = ["indie games", "specialty coffee", "her cat Bicho"]
    assert relevant_to(items, ["coffee", "bicho"]) == ["specialty coffee", "her cat Bicho"]
    assert relevant_to(items, ["taxes"]) == []
    assert relevant_to(items, []) == []
