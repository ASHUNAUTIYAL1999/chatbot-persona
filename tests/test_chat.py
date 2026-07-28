import asyncio
import json

from app.services.chat_service import BACKGROUND_TASKS
from app.services.llm_client import get_llm_client
from tests.conftest import PERSONA_PAYLOAD


async def create_persona_and_conversation(client) -> tuple[str, str]:
    persona = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()
    conv = (
        await client.post("/conversations", json={"persona_id": persona["id"]})
    ).json()
    return persona["id"], conv["id"]


def parse_sse(text: str) -> list[dict]:
    return [
        json.loads(line[len("data: "):])
        for line in text.splitlines()
        if line.startswith("data: ")
    ]


async def drain_background_tasks():
    while BACKGROUND_TASKS:
        await asyncio.gather(*list(BACKGROUND_TASKS), return_exceptions=True)


async def test_start_conversation_requires_existing_persona(client):
    res = await client.post("/conversations", json={"persona_id": "nope"})
    assert res.status_code == 404


async def test_chat_streams_sse_and_persists_both_messages(client, mock_llm):
    _, conversation_id = await create_persona_and_conversation(client)

    async with client.stream(
        "POST", f"/chat/{conversation_id}", json={"message": "hey maya, long week?"}
    ) as res:
        assert res.status_code == 200
        assert res.headers["content-type"].startswith("text/event-stream")
        body = await res.aread()

    events = parse_sse(body.decode())
    tokens = [e["text"] for e in events if e["type"] == "token"]
    assert "".join(tokens) == "hey! long day, how was yours?"
    assert events[-1]["type"] == "done"

    await drain_background_tasks()

    res = await client.get(f"/conversations/{conversation_id}/messages")
    messages = res.json()
    assert [m["role"] for m in messages] == ["user", "persona"]
    assert messages[0]["content"] == "hey maya, long week?"
    assert messages[1]["content"] == "hey! long day, how was yours?"

    # the LLM was called with the persona system prompt and the user message
    assert len(mock_llm.stream_calls) == 1
    call = mock_llm.stream_calls[0]
    assert "You are Maya" in call["system"]
    assert call["messages"][-1] == {"role": "user", "content": "hey maya, long week?"}


async def test_chat_sends_a_cacheable_persona_core(client, mock_llm):
    _, conversation_id = await create_persona_and_conversation(client)

    async with client.stream(
        "POST", f"/chat/{conversation_id}", json={"message": "hey"}
    ) as res:
        await res.aread()
    await drain_background_tasks()

    blocks = mock_llm.stream_calls[0]["system_blocks"]
    assert blocks[0]["cache_control"] == {"type": "ephemeral"}
    assert "You are Maya" in blocks[0]["text"]
    # Turn-specific content must sit after the breakpoint or the cache never hits.
    assert "# READING THE ROOM" in blocks[1]["text"]


async def test_chat_adapts_the_prompt_to_the_incoming_message(client, mock_llm):
    _, conversation_id = await create_persona_and_conversation(client)

    async with client.stream(
        "POST", f"/chat/{conversation_id}", json={"message": "ugh i'm so exhausted today"}
    ) as res:
        await res.aread()
    await drain_background_tasks()

    system = mock_llm.stream_calls[0]["system"]
    assert "They're venting" in system
    assert "no advice unless they ask" in system


async def test_chat_history_feeds_next_turn(client, mock_llm):
    _, conversation_id = await create_persona_and_conversation(client)

    for text in ["first message", "second message"]:
        async with client.stream(
            "POST", f"/chat/{conversation_id}", json={"message": text}
        ) as res:
            await res.aread()
    await drain_background_tasks()

    second_call = mock_llm.stream_calls[1]
    contents = [m["content"] for m in second_call["messages"]]
    assert "first message" in contents  # sliding-window history included
    assert contents[-1] == "second message"


class FailingLLM:
    """Raises before yielding anything — exercises the in-character fallback."""

    async def stream(self, **kwargs):
        raise RuntimeError("provider down")
        yield  # pragma: no cover — makes this an async generator

    async def complete(self, **kwargs):
        return "[]"


async def test_chat_falls_back_in_character_on_llm_failure(app, client):
    failing = FailingLLM()
    app.dependency_overrides[get_llm_client] = lambda: failing
    app.state.llm_client = failing

    _, conversation_id = await create_persona_and_conversation(client)
    async with client.stream(
        "POST", f"/chat/{conversation_id}", json={"message": "hello?"}
    ) as res:
        body = await res.aread()
    await drain_background_tasks()

    events = parse_sse(body.decode())
    tokens = "".join(e["text"] for e in events if e["type"] == "token")
    assert tokens == "ugh my phone is acting up, say that again?"

    res = await client.get(f"/conversations/{conversation_id}/messages")
    messages = res.json()
    assert messages[1]["content"] == "ugh my phone is acting up, say that again?"


async def test_chat_404_for_unknown_conversation(client):
    res = await client.post("/chat/not-a-conversation", json={"message": "hi"})
    assert res.status_code == 404


async def test_empty_message_rejected(client):
    _, conversation_id = await create_persona_and_conversation(client)
    res = await client.post(f"/chat/{conversation_id}", json={"message": ""})
    assert res.status_code == 422
