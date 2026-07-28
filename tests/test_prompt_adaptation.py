"""Covers the adaptive half of the prompt: signals, caching, anti-repetition."""
from app.services.conversation_state import read_conversation
from app.services.prompt_builder import build_system_blocks, build_system_prompt
from tests.test_conversation_state import make_persona, turns


def prompt_for(history, user_text, facts=None, summary=None) -> str:
    persona = make_persona()
    signals = read_conversation(history, user_text, persona)
    return build_system_prompt(persona, facts or [], summary, signals=signals)


# --- prompt caching ------------------------------------------------------- #


def test_prompt_is_two_blocks_with_one_cache_breakpoint():
    blocks = build_system_blocks(make_persona(), [], None)
    assert len(blocks) == 2
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in blocks[1]


def test_persona_core_is_byte_identical_across_turns():
    """The cached block must not move, or every turn pays for the whole prompt."""
    persona = make_persona()
    early = build_system_blocks(persona, [], None)
    later = build_system_blocks(
        persona,
        ["works in fintech"],
        "They talked about the exam.",
        signals=read_conversation(
            turns(("user", "hey"), ("persona", "lol hey")), "WHAT!!", persona
        ),
    )
    assert early[0]["text"] == later[0]["text"]
    assert early[1]["text"] != later[1]["text"]


def test_turn_specific_content_lands_after_the_breakpoint():
    persona = make_persona()
    blocks = build_system_blocks(persona, ["works in fintech"], "Earlier they chatted.")
    core, turn = blocks[0]["text"], blocks[1]["text"]
    assert "works in fintech" in turn and "works in fintech" not in core
    assert "Earlier they chatted." in turn
    # The identity lock and few-shot examples stay in the cached half.
    assert "You are Maya" in core
    assert "match this voice exactly" in core


# --- voice fingerprint ---------------------------------------------------- #


def test_measured_voice_rules_are_included():
    prompt = build_system_prompt(make_persona(), [], None)
    assert "# VOICE FINGERPRINT" in prompt
    assert "Median message length" in prompt


# --- adaptation to the user ----------------------------------------------- #


def test_clipped_user_gets_a_one_line_instruction():
    history = turns(("user", "yeah"), ("persona", "lol ok"), ("user", "nah"))
    assert "One line back" in prompt_for(history, "same")


def test_expansive_user_unlocks_a_longer_reply():
    prompt = prompt_for([], " ".join(["word"] * 40))
    assert "two or three" in prompt


def test_venting_suppresses_advice():
    assert "no advice unless they ask" in prompt_for([], "ugh i'm so exhausted")


def test_direct_question_must_be_answered_first():
    prompt = prompt_for([], "what did you do yesterday?")
    assert "Answer it in your first line" in prompt


def test_personal_turn_changes_the_brief():
    history = turns(("user", "my grandmother died"), ("persona", "oh no"))
    assert "This has gotten personal" in prompt_for(history, "yeah")


def test_high_energy_is_mirrored():
    assert "Their energy is up" in prompt_for([], "WAIT WHAT!! no way")


# --- anti-repetition ------------------------------------------------------ #


def test_recent_openers_are_banned_for_the_turn():
    history = turns(
        ("persona", "lol classic bicho"),
        ("user", "right?"),
        ("persona", "lol nooo not again"),
    )
    prompt = prompt_for(history, "anyway")
    assert "Do NOT open with" in prompt
    assert '"lol classic"' in prompt


def test_overused_tic_is_rationed():
    history = turns(
        ("persona", "lol yeah"),
        ("user", "ok"),
        ("persona", "lol wait"),
        ("user", "ok"),
        ("persona", "lol stop"),
    )
    assert 'leaned on "lol"' in prompt_for(history, "anyway")


def test_generic_assistant_phrases_are_banned():
    prompt = build_system_prompt(make_persona(), [], None)
    assert "I'm so sorry to hear that" in prompt
    assert "Thanks for sharing" in prompt


def test_back_to_back_questions_stop_the_interrogation():
    history = turns(
        ("persona", "how was it?"),
        ("user", "fine"),
        ("persona", "and the flight?"),
    )
    prompt = prompt_for(history, "long")
    assert "Let them lead" in prompt
    assert "# NUDGE" not in prompt


# --- context selection ---------------------------------------------------- #


def test_live_interests_and_opinions_are_surfaced():
    history = turns(
        ("user", "the coffee here is terrible"),
        ("persona", "terrible coffee is a crime"),
    )
    prompt = prompt_for(history, "genuinely undrinkable")
    assert "specialty coffee" in prompt
    assert "You have a view on this" in prompt


def test_unrelated_conversation_surfaces_nothing():
    prompt = prompt_for([], "my landlord raised the rent")
    assert "Live threads you can pull on" not in prompt
    assert "You have a view on this" not in prompt


# --- reasoning brief ------------------------------------------------------ #


def test_reasoning_checklist_is_last_and_persona_specific():
    prompt = prompt_for([], "hey")
    assert "# THIS TURN" in prompt
    assert "What would Maya actually feel" in prompt
    assert "send only the message itself" in prompt


def test_signals_are_optional():
    """Callers without a live conversation still get a valid prompt."""
    prompt = build_system_prompt(make_persona(), [], None)
    assert "# READING THE ROOM" not in prompt
    assert "# THIS TURN" in prompt
