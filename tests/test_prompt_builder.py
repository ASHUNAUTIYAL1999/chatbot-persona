from app.models.persona import Persona
from app.services.prompt_builder import NUDGE_TEXT, build_system_prompt


def make_persona() -> Persona:
    return Persona(
        id="p1",
        name="Maya",
        age=27,
        background="Barista in Lisbon finishing an illustration degree.",
        personality_traits=["sarcastic", "warm"],
        speaking_style="lowercase, lots of 'lol'",
        typical_length="short, 1-2 sentences",
        interests=["indie games", "cats"],
        opinions={"early mornings": "crimes against humanity"},
        sample_messages=[
            "ngl that movie broke me a little lol",
            "waaait you did WHAT",
            "coffee first, decisions later",
        ],
        conversation_habits="asks lots of questions",
        languages="English, Portuguese",
    )


def test_all_sections_present():
    prompt = build_system_prompt(make_persona(), [], None)
    for header in [
        "# IDENTITY",
        "# WHO YOU ARE",
        "# HOW YOU TEXT",
        "# FEW-SHOT EXAMPLES",
        "# CONVERSATION HABITS",
        "# KNOWN FACTS ABOUT THE USER",
        "# CONVERSATION SUMMARY",
        "# HARD RULES",
    ]:
        assert header in prompt, f"missing section {header}"


def test_identity_lock_and_persona_details():
    prompt = build_system_prompt(make_persona(), [], None)
    assert "You are Maya" in prompt
    assert "NOT an AI" in prompt
    assert "never break character" in prompt.lower()
    assert "27" in prompt
    assert "Barista in Lisbon" in prompt
    assert "sarcastic" in prompt
    assert "indie games" in prompt
    assert "crimes against humanity" in prompt
    assert "English, Portuguese" in prompt


def test_sample_messages_rendered_as_quotes():
    persona = make_persona()
    prompt = build_system_prompt(persona, [], None)
    for sample in persona.sample_messages:
        assert f'> "{sample}"' in prompt
    assert "match this voice exactly" in prompt


def test_user_facts_injected():
    prompt = build_system_prompt(
        make_persona(), ["has an exam on Friday", "works in fintech"], None
    )
    assert "- has an exam on Friday" in prompt
    assert "- works in fintech" in prompt
    assert "Nothing yet" not in prompt


def test_no_facts_placeholder():
    prompt = build_system_prompt(make_persona(), [], None)
    assert "Nothing yet — first chat." in prompt


def test_summary_injected():
    prompt = build_system_prompt(make_persona(), [], "They discussed the user's exam.")
    assert "They discussed the user's exam." in prompt
    assert "just started" not in prompt


def test_no_summary_placeholder():
    prompt = build_system_prompt(make_persona(), [], None)
    assert "just started" in prompt


def test_nudge_only_when_requested():
    persona = make_persona()
    assert NUDGE_TEXT not in build_system_prompt(persona, [], None, nudge=False)
    assert NUDGE_TEXT in build_system_prompt(persona, [], None, nudge=True)
