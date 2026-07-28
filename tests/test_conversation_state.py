from app.models.message import Message
from app.models.persona import Persona
from app.services.conversation_state import read_conversation


def make_persona() -> Persona:
    return Persona(
        id="p1",
        name="Maya",
        age=27,
        background="Barista in Lisbon finishing an illustration degree.",
        personality_traits=["sarcastic", "warm"],
        speaking_style="lowercase, lots of 'lol'",
        typical_length="short, 1-2 sentences",
        interests=["indie games", "specialty coffee", "her cat Bicho"],
        opinions={
            "instant coffee": "an insult, would rather drink water",
            "early mornings": "crimes against humanity",
        },
        sample_messages=[
            "ngl that movie broke me a little lol",
            "waaait you did WHAT",
            "coffee first, decisions later",
        ],
        conversation_habits="asks lots of questions",
        languages="English, Portuguese",
    )


def turns(*pairs: tuple[str, str]) -> list[Message]:
    return [Message(role=role, content=content) for role, content in pairs]


def read(history, user_text, persona=None):
    return read_conversation(history, user_text, persona or make_persona())


# --- intent -------------------------------------------------------------- #


def test_venting_beats_the_literal_question():
    # A question mark doesn't make "ugh why is everything awful" a request for facts.
    signals = read([], "ugh why is this week so awful? i'm exhausted")
    assert signals.intent == "venting"
    assert signals.open_question is True  # still flagged so it isn't ignored


def test_direct_question_detected():
    assert read([], "what did you end up doing yesterday?").intent == "question"


def test_good_news_detected():
    assert read([], "guess what, i passed the exam").intent == "news"


def test_planning_detected():
    assert read([], "are you free this weekend?").intent == "planning"


def test_bare_greeting_detected():
    assert read([], "hey").intent == "greeting"


def test_plain_continuation():
    assert read([], "the blue one on the left").intent == "continuing"


# --- register and energy -------------------------------------------------- #


def test_clipped_user_detected():
    history = turns(("user", "yeah"), ("persona", "lol ok"), ("user", "nah"))
    assert read(history, "same").register == "clipped"


def test_expansive_user_detected():
    long_message = " ".join(["word"] * 40)
    assert read([], long_message).register == "expansive"


def test_high_energy_from_shouting():
    assert read([], "WAIT WHAT!! no way").energy == "high"


def test_low_energy_from_a_dead_reply():
    assert read([], "sure").energy == "low"


def test_user_style_mirrored():
    signals = read([], "lol yeah 😂")
    assert signals.user_lowercase is True
    assert signals.user_uses_emoji is True


# --- repetition guards ---------------------------------------------------- #


def test_recent_openers_collected():
    history = turns(
        ("persona", "lol classic bicho"),
        ("user", "right?"),
        ("persona", "lol nooo not again"),
    )
    assert read(history, "anyway").recent_openers == ("lol classic", "lol nooo")


def test_overused_tic_flagged():
    history = turns(
        ("persona", "lol yeah"),
        ("user", "ok"),
        ("persona", "lol wait"),
        ("user", "ok"),
        ("persona", "lol stop"),
    )
    assert "lol" in read(history, "anyway").overused_phrases


def test_occasional_tic_not_flagged():
    history = turns(("persona", "lol yeah"), ("user", "ok"), ("persona", "lol wait"))
    assert read(history, "anyway").overused_phrases == ()


def test_back_to_back_questions_suppress_the_nudge():
    history = turns(
        ("persona", "how was it?"),
        ("user", "fine"),
        ("persona", "and the flight?"),
    )
    signals = read(history, "long")
    assert signals.question_pressure is True
    assert signals.should_ask_question is False


# --- context selection ---------------------------------------------------- #


def test_live_topics_need_more_than_one_mention():
    history = turns(
        ("user", "the coffee machine broke again"),
        ("persona", "not the coffee machine"),
        ("user", "unrelated tangent about hedgehogs"),
    )
    topics = read(history, "anyway").live_topics
    assert "coffee" in topics
    assert "hedgehogs" not in topics  # mentioned once, not a thread


def test_only_contextually_live_interests_surface():
    history = turns(
        ("user", "the coffee here is terrible"),
        ("persona", "terrible coffee is a crime"),
    )
    signals = read(history, "genuinely undrinkable")
    assert signals.relevant_interests == ("specialty coffee",)
    assert any("instant coffee" in op for op in signals.relevant_opinions)


def test_nothing_forced_when_conversation_is_unrelated():
    signals = read([], "my landlord raised the rent")
    assert signals.relevant_interests == ()
    assert signals.relevant_opinions == ()
    assert signals.live_topics == ()


# --- conversation position ------------------------------------------------ #


def test_first_message_is_an_opening():
    assert read([], "hey").is_opening is True


def test_later_message_is_not_an_opening():
    history = turns(("user", "hey"), ("persona", "hey you"))
    assert read(history, "how's things").is_opening is False


def test_personal_depth_detected():
    history = turns(("user", "my grandmother died last week"), ("persona", "oh no"))
    assert read(history, "yeah").depth == "personal"


def test_small_talk_stays_surface():
    assert read([], "did you see the game").depth == "surface"
