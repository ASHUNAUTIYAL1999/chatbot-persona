from dataclasses import dataclass

from app.auth.security import hash_password
from app.models.conversation import Conversation
from app.models.message import Message
from app.models.persona import Persona
from app.models.user import User
from app.services import memory
from app.services.llm_client import MockLLMClient
from tests.conftest import PERSONA_PAYLOAD, TEST_PASSWORD


@dataclass
class FakeMsg:
    role: str
    content: str


# ---------------------------------------------------------------- nudge logic
def test_nudge_triggers_after_three_questionless_replies():
    msgs = [
        FakeMsg("user", "hey"),
        FakeMsg("persona", "hey yourself"),
        FakeMsg("user", "what's up"),
        FakeMsg("persona", "not much, tired"),
        FakeMsg("user", "same"),
        FakeMsg("persona", "lol classic monday"),
    ]
    assert memory.needs_question_nudge(msgs) is True


def test_no_nudge_when_recent_reply_has_question():
    msgs = [
        FakeMsg("persona", "no way"),
        FakeMsg("persona", "lol"),
        FakeMsg("persona", "wait how did that go?"),
    ]
    assert memory.needs_question_nudge(msgs) is False


def test_question_resets_the_counter():
    msgs = [
        FakeMsg("persona", "no way"),
        FakeMsg("persona", "lol"),
        FakeMsg("persona", "how?"),
        FakeMsg("persona", "hm"),
        FakeMsg("persona", "yeah"),
    ]
    # only 2 question-less replies since the last "?"
    assert memory.needs_question_nudge(msgs) is False


def test_nudge_ignores_user_messages():
    msgs = [FakeMsg("user", "???")] + [FakeMsg("persona", f"reply {i}") for i in range(3)]
    assert memory.needs_question_nudge(msgs) is True


# --------------------------------------------------------------- db fixtures
async def seed_conversation(db_session, n_messages: int) -> Conversation:
    persona = Persona(**PERSONA_PAYLOAD)
    # Conversations are owned, so one has to exist here even though none of the
    # memory logic below looks at who the owner is.
    owner = User(
        email="memory-owner@example.com",
        username="memory-owner",
        hashed_password=hash_password(TEST_PASSWORD),
    )
    db_session.add_all([persona, owner])
    await db_session.flush()
    conversation = Conversation(persona_id=persona.id, user_id=owner.id)
    db_session.add(conversation)
    await db_session.flush()
    for i in range(n_messages):
        role = "user" if i % 2 == 0 else "persona"
        db_session.add(
            Message(conversation_id=conversation.id, role=role, content=f"message {i}")
        )
    await db_session.commit()
    return conversation


# -------------------------------------------------------------- summarization
async def test_summarization_triggers_past_30_messages(db_session):
    conversation = await seed_conversation(db_session, 31)
    llm = MockLLMClient(complete_response="A tidy running summary.")

    did = await memory.maybe_summarize(db_session, llm, conversation)

    assert did is True
    assert conversation.summary == "A tidy running summary."
    assert conversation.summarized_upto == 31 - memory.SLIDING_WINDOW
    assert len(llm.complete_calls) == 1
    # the merged transcript contains the oldest message, not the recent window
    prompt = llm.complete_calls[0]["messages"][0]["content"]
    assert "message 0" in prompt
    assert "message 30" not in prompt


async def test_summarization_not_triggered_at_threshold(db_session):
    conversation = await seed_conversation(db_session, 30)
    llm = MockLLMClient(complete_response="should never be used")

    did = await memory.maybe_summarize(db_session, llm, conversation)

    assert did is False
    assert conversation.summary is None
    assert llm.complete_calls == []


async def test_summarization_skips_already_folded_messages(db_session):
    conversation = await seed_conversation(db_session, 31)
    llm = MockLLMClient(complete_response="summary v1")
    await memory.maybe_summarize(db_session, llm, conversation)

    # No new messages -> nothing new to fold, no extra LLM call.
    did = await memory.maybe_summarize(db_session, llm, conversation)
    assert did is False
    assert len(llm.complete_calls) == 1


# ------------------------------------------------------------ fact extraction
async def test_fact_extraction_every_sixth_user_message(db_session):
    # 12 messages alternating user/persona -> 6 user messages
    conversation = await seed_conversation(db_session, 12)
    llm = MockLLMClient(
        complete_response='["has an exam on Friday", "lives in Berlin"]'
    )

    new_facts = await memory.maybe_extract_facts(db_session, llm, conversation)

    assert new_facts == ["has an exam on Friday", "lives in Berlin"]
    await db_session.refresh(conversation)
    assert [f.fact for f in conversation.user_facts] == new_facts


async def test_fact_extraction_skipped_off_cycle(db_session):
    # 10 messages -> 5 user messages, not a multiple of 6
    conversation = await seed_conversation(db_session, 10)
    llm = MockLLMClient(complete_response='["should not be stored"]')

    new_facts = await memory.maybe_extract_facts(db_session, llm, conversation)

    assert new_facts == []
    assert llm.complete_calls == []


async def test_fact_extraction_skips_duplicates(db_session):
    conversation = await seed_conversation(db_session, 12)
    from app.models.user_fact import UserFact

    db_session.add(
        UserFact(conversation_id=conversation.id, fact="has an exam on Friday")
    )
    await db_session.commit()

    llm = MockLLMClient(complete_response='["Has an Exam on Friday", "new fact"]')
    new_facts = await memory.maybe_extract_facts(db_session, llm, conversation)

    assert new_facts == ["new fact"]


def test_parse_json_list_tolerates_prose():
    raw = 'Sure! Here you go:\n["a fact", "another"]\nHope that helps.'
    assert memory._parse_json_string_list(raw) == ["a fact", "another"]
    assert memory._parse_json_string_list("[]") == []
    assert memory._parse_json_string_list("no json here") == []
