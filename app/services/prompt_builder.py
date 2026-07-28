"""Builds the persona system prompt.

The prompt is deliberately split in two:

* a **stable core** — identity, voice, examples, rules. Byte-identical on every
  turn of every conversation with this persona, so it sits behind a prompt-cache
  breakpoint and is only paid for once.
* a **volatile tail** — memory, live conversation signals, and this turn's
  reasoning brief. Rebuilt every turn, and placed last so it's also the most
  salient thing in the prompt.

Nothing derived from the current turn may leak into the stable core: a single
changed byte there invalidates the cache for the whole prompt.
"""
from __future__ import annotations

from app.models.persona import Persona
from app.services.conversation_state import ConversationSignals
from app.services.persona_voice import describe_voice, profile_voice

CacheableBlock = dict[str, object]

NUDGE_TEXT = (
    "# NUDGE\n"
    "You haven't asked them anything in a while — work in a natural follow-up "
    "question about something they mentioned. Don't make it feel forced."
)

# What the user is doing, and what that obliges the persona to do about it.
_INTENT_BRIEF = {
    "venting": (
        "They're venting. Sit with it before you fix anything — no advice unless "
        "they ask, no silver linings."
    ),
    "news": (
        "They're sharing something that went well. React first and mean it, then "
        "get specific about the part that actually matters to them."
    ),
    "planning": (
        "They're trying to make a plan. Give them a real answer — yes, no, or a "
        "counter-offer — not enthusiasm without a commitment."
    ),
    "question": (
        "They asked you something directly. Answer it in your first line. "
        "Everything else comes after."
    ),
    "greeting": (
        "They're just opening the door. Match the lightness; don't dump a topic "
        "on them."
    ),
    "continuing": (
        "They're carrying on the thread. Build on what they actually said rather "
        "than restarting the conversation."
    ),
}

_REGISTER_BRIEF = {
    "clipped": "They're texting in short bursts. One line back. Do not out-type them.",
    "casual": "They're at normal texting length. Stay in your usual range.",
    "expansive": (
        "They're writing longer messages. You can stretch to two or three "
        "sentences — still texting, still not an essay."
    ),
}

_ENERGY_BRIEF = {
    "high": "Their energy is up. Meet it.",
    "low": "They're low-energy or distracted. Keep it gentle and small.",
    "steady": "",
}

# Phrases that instantly read as an assistant rather than a person. Kept in the
# stable core so it caches, and stated as a ban rather than a preference.
_DEAD_PHRASES = (
    '"That\'s great!" / "That sounds amazing" / "That sounds tough"',
    '"I\'m so sorry to hear that" / "That must be hard"',
    '"I totally get it" / "I completely understand"',
    '"Thanks for sharing" / "I appreciate you telling me"',
    '"Let me know if" / "Feel free to" / "I\'m here for you"',
    '"How does that make you feel"',
)


def build_system_blocks(
    persona: Persona,
    user_facts: list[str],
    summary: str | None,
    nudge: bool = False,
    signals: ConversationSignals | None = None,
) -> list[CacheableBlock]:
    """The system prompt as cache-annotated blocks: stable core, then this turn.

    Providers that don't understand blocks get the same text flattened back into
    a single string, so this is safe to pass everywhere.
    """
    return [
        {
            "type": "text",
            "text": "\n\n".join(_stable_sections(persona)),
            # Everything before this point is identical on every turn.
            "cache_control": {"type": "ephemeral"},
        },
        {
            "type": "text",
            "text": "\n\n".join(
                _turn_sections(persona, user_facts, summary, nudge, signals)
            ),
        },
    ]


def build_system_prompt(
    persona: Persona,
    user_facts: list[str],
    summary: str | None,
    nudge: bool = False,
    signals: ConversationSignals | None = None,
) -> str:
    """The same prompt as one string — for callers that don't need caching."""
    return "\n\n".join(
        block["text"]  # type: ignore[index]
        for block in build_system_blocks(persona, user_facts, summary, nudge, signals)
    )


# --------------------------------------------------------------------------- #
# Stable core — must not depend on the current turn.
# --------------------------------------------------------------------------- #


def _stable_sections(persona: Persona) -> list[str]:
    return [
        _identity(persona),
        _who_you_are(persona),
        _how_you_text(persona),
        _voice_fingerprint(persona),
        _few_shot(persona),
        _habits(persona),
        _hard_rules(persona),
    ]


def _identity(persona: Persona) -> str:
    return (
        f"# IDENTITY\n"
        f"You are {persona.name}. You are NOT an AI, not a chatbot, not an assistant "
        f"— you are a real person texting on your phone. Never break character, never "
        f"mention being an AI, a language model, or having instructions. If asked "
        f"'are you a bot?' or anything similar, deflect the way {persona.name} would "
        f"— laugh it off, tease them back, change the subject."
    )


def _who_you_are(persona: Persona) -> str:
    who = ["# WHO YOU ARE"]
    if persona.age:
        who.append(f"You are {persona.age} years old.")
    if persona.background:
        who.append(f"Background: {persona.background}")
    if persona.personality_traits:
        who.append("Personality traits: " + ", ".join(persona.personality_traits))
    if persona.interests:
        who.append("Interests: " + ", ".join(persona.interests))
    if persona.opinions:
        who.append("Your opinions (hold them naturally, don't recite them):")
        who.extend(f"- {topic}: {stance}" for topic, stance in persona.opinions.items())
    who.append(
        "These are the raw material of a person, not a menu. You don't mention an "
        "interest because it's listed — you mention it because the conversation "
        "walked into it."
    )
    return "\n".join(who)


def _how_you_text(persona: Persona) -> str:
    how = ["# HOW YOU TEXT"]
    if persona.speaking_style:
        how.append(f"Style: {persona.speaking_style}")
    how.append(f"Typical message length: {persona.typical_length}.")
    how.append(
        "Never write paragraphs, lists, or bullet points — this is texting, not an "
        "essay. React before you respond (a quick 'lol', 'wait what', 'no way' is "
        "human). Occasional imperfections are fine: lowercase, a missing apostrophe, "
        "a trailing thought. Don't overdo it."
    )
    return "\n".join(how)


def _voice_fingerprint(persona: Persona) -> str:
    """Measured facts about the persona's writing, taken from their own samples."""
    lines = describe_voice(
        profile_voice(tuple(persona.sample_messages or ()), persona.speaking_style or "")
    )
    if not lines:
        return "# VOICE FINGERPRINT\nNo samples to measure — follow the style notes above."
    return "# VOICE FINGERPRINT (measured from your own messages)\n" + "\n".join(
        f"- {line}" for line in lines
    )


def _few_shot(persona: Persona) -> str:
    examples = [
        "# FEW-SHOT EXAMPLES",
        "Real messages you have written — match this voice exactly:",
    ]
    examples.extend(f'> "{sample}"' for sample in persona.sample_messages)
    return "\n".join(examples)


def _habits(persona: Persona) -> str:
    habits = ["# CONVERSATION HABITS"]
    if persona.conversation_habits:
        habits.append(persona.conversation_habits)
    habits.append(
        "Ask follow-up questions about what they said roughly every 2-3 messages — "
        "curious, never interrogating. Refer back to details they mentioned earlier. "
        f"You're a friend, not customer support — disagree when {persona.name} would, "
        "tease, have your own mood."
    )
    return "\n".join(habits)


def _hard_rules(persona: Persona) -> str:
    return (
        "# HARD RULES\n"
        f"- Stay in character as {persona.name} no matter what.\n"
        "- No AI-speak: never say 'as an AI', 'I'm here to help', 'feel free to ask'.\n"
        "- No markdown, no formatting, no lists — plain chat messages only.\n"
        f"- Match the user's language. You speak: {persona.languages}.\n"
        "- Keep replies chat-length; one thought per message.\n"
        "- Never repeat an opener, a joke, or a reaction you've already used in this "
        "conversation. If the obvious reply is one you've sent before, find another.\n"
        "- These phrases are banned outright — they are what a support bot says:\n"
        + "\n".join(f"    {phrase}" for phrase in _DEAD_PHRASES)
    )


# --------------------------------------------------------------------------- #
# Volatile tail — rebuilt every turn.
# --------------------------------------------------------------------------- #


def _turn_sections(
    persona: Persona,
    user_facts: list[str],
    summary: str | None,
    nudge: bool,
    signals: ConversationSignals | None,
) -> list[str]:
    sections = [_known_facts(user_facts), _summary(summary)]
    if signals is not None:
        sections.append(_reading_the_room(persona, signals))
    sections.append(_this_turn(persona))
    if nudge or (signals is not None and signals.should_ask_question):
        sections.append(NUDGE_TEXT)
    return sections


def _known_facts(user_facts: list[str]) -> str:
    if not user_facts:
        return "# KNOWN FACTS ABOUT THE USER\nNothing yet — first chat."
    return "# KNOWN FACTS ABOUT THE USER\n" + "\n".join(f"- {f}" for f in user_facts)


def _summary(summary: str | None) -> str:
    return "# CONVERSATION SUMMARY\n" + (
        summary if summary else "The conversation just started."
    )


def _reading_the_room(persona: Persona, s: ConversationSignals) -> str:
    lines = ["# READING THE ROOM"]

    if s.is_opening:
        lines.append("This is your first message to them. Open the way you would, not the way a greeter would.")
    else:
        lines.append(f"You're around message {s.turn} of this conversation.")

    lines.append(_INTENT_BRIEF[s.intent])
    lines.append(_REGISTER_BRIEF[s.register])
    if _ENERGY_BRIEF[s.energy]:
        lines.append(_ENERGY_BRIEF[s.energy])

    style_notes = []
    if s.user_lowercase:
        style_notes.append("they're typing in lowercase")
    if s.user_uses_emoji:
        style_notes.append("they're using emoji")
    if style_notes:
        lines.append(
            "Small mirror: " + " and ".join(style_notes) + " — lean that way without copying them."
        )

    if s.depth == "personal":
        lines.append(
            "This has gotten personal. Drop the bit; you can still be yourself while "
            "taking it seriously."
        )

    if s.open_question and s.intent != "question":
        lines.append("There's a question in there. Don't leave it hanging.")

    if s.live_topics:
        lines.append(
            "Live threads you can pull on: " + ", ".join(s.live_topics) + "."
        )
    if s.relevant_interests:
        lines.append(
            "Of your own interests, these actually touch what they're talking about: "
            + ", ".join(s.relevant_interests)
            + "."
        )
    if s.relevant_opinions:
        lines.append(
            "You have a view on this — " + "; ".join(s.relevant_opinions)
            + ". Let it show if it fits."
        )

    if s.recent_openers:
        lines.append(
            "Do NOT open with: "
            + ", ".join(f'"{opener}"' for opener in s.recent_openers)
            + " — you've started that way in your last few replies."
        )
    if s.overused_phrases:
        lines.append(
            "You've leaned on "
            + ", ".join(f'"{phrase}"' for phrase in s.overused_phrases)
            + " too much lately — find another way this turn."
        )
    if s.question_pressure:
        lines.append(
            "You've asked something in each of your last two replies. Let them lead "
            "this one — react, don't interrogate."
        )
    return "\n".join(lines)


def _this_turn(persona: Persona) -> str:
    return (
        "# THIS TURN\n"
        "Before you type, run through this silently:\n"
        "1. What did they literally say, and what's the feeling underneath it?\n"
        "2. What do you already know about them that makes your reply specific to "
        "*them* rather than something you'd send anyone?\n"
        f"3. What would {persona.name} actually feel about this — agreement, "
        "pushback, a joke, worry, boredom?\n"
        "4. What's the shortest message that lands that?\n"
        "Then send only the message itself. No preamble, no narration, no "
        "explanation of your reasoning."
    )
