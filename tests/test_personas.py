from app.services.chat_service import BACKGROUND_TASKS
from tests.conftest import PERSONA_PAYLOAD


async def drain_background_tasks():
    import asyncio

    while BACKGROUND_TASKS:
        await asyncio.gather(*list(BACKGROUND_TASKS), return_exceptions=True)


async def test_create_persona_happy_path(client):
    res = await client.post("/personas", json=PERSONA_PAYLOAD)
    assert res.status_code == 201
    body = res.json()
    assert body["name"] == "Maya"
    assert body["id"]
    assert len(body["sample_messages"]) == 3
    assert body["opinions"]["pineapple pizza"].startswith("genuinely great")


async def test_create_persona_requires_three_sample_messages(client):
    payload = {**PERSONA_PAYLOAD, "sample_messages": ["only one", "and two"]}
    res = await client.post("/personas", json=payload)
    assert res.status_code == 422


async def test_create_persona_rejects_blank_samples(client):
    payload = {**PERSONA_PAYLOAD, "sample_messages": ["real one", "  ", ""]}
    res = await client.post("/personas", json=payload)
    assert res.status_code == 422


async def test_list_and_get_personas(client):
    created = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()

    res = await client.get("/personas")
    assert res.status_code == 200
    assert [p["id"] for p in res.json()] == [created["id"]]

    res = await client.get(f"/personas/{created['id']}")
    assert res.status_code == 200
    assert res.json()["name"] == "Maya"


async def test_get_missing_persona_returns_404(client):
    res = await client.get("/personas/does-not-exist")
    assert res.status_code == 404


async def test_update_persona_partial(client):
    created = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()

    res = await client.put(
        f"/personas/{created['id']}",
        json={"name": "Maya v2", "interests": ["surfing"]},
    )
    assert res.status_code == 200
    body = res.json()
    assert body["name"] == "Maya v2"
    assert body["interests"] == ["surfing"]
    # untouched fields survive a partial update
    assert body["background"] == PERSONA_PAYLOAD["background"]


async def test_delete_persona(client):
    created = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()

    res = await client.delete(f"/personas/{created['id']}")
    assert res.status_code == 204

    res = await client.get(f"/personas/{created['id']}")
    assert res.status_code == 404


async def test_persona_reports_its_conversation_count(client):
    """The delete confirmation quotes this number, so it has to be real."""
    created = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()
    assert created["conversation_count"] == 0

    for _ in range(2):
        await client.post("/conversations", json={"persona_id": created["id"]})

    assert (await client.get(f"/personas/{created['id']}")).json()["conversation_count"] == 2
    listed = (await client.get("/personas")).json()
    assert listed[0]["conversation_count"] == 2


async def test_delete_persona_cascades_conversations_and_messages(client):
    """SQLite has FK enforcement off by default — this proves the ORM-level
    cascade does the work, which is what the UI warning promises."""
    persona = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()
    conversation = (
        await client.post("/conversations", json={"persona_id": persona["id"]})
    ).json()
    async with client.stream(
        "POST", f"/chat/{conversation['id']}", json={"message": "hey"}
    ) as res:
        await res.aread()
    await drain_background_tasks()

    assert len((await client.get(f"/conversations/{conversation['id']}/messages")).json()) == 2

    assert (await client.delete(f"/personas/{persona['id']}")).status_code == 204

    # The conversation and its messages go with the persona.
    res = await client.get(f"/conversations/{conversation['id']}/messages")
    assert res.status_code == 404


async def test_create_persona_returns_the_derived_voice_profile(client):
    """Whoever authors a persona should see what their samples actually taught it."""
    body = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()

    profile = body["voice_profile"]
    assert any("Median message length" in line for line in profile)
    assert any("lowercase" in line for line in profile)


async def test_create_persona_normalises_messy_input(client):
    payload = {
        **PERSONA_PAYLOAD,
        "interests": ["  coffee ", "Coffee", "indie games"],
        "personality_traits": ["warm", "warm", " sarcastic "],
        "opinions": {"  early mornings ": " a crime ", "blank": "   "},
    }
    body = (await client.post("/personas", json=payload)).json()

    # Duplicates and whitespace become repetition in the prompt, so they're stripped.
    assert body["interests"] == ["coffee", "indie games"]
    assert body["personality_traits"] == ["warm", "sarcastic"]
    assert body["opinions"] == {"early mornings": "a crime"}


async def test_create_persona_rejects_duplicate_samples(client):
    """Three copies of one message is one example, and it skews the voice measurements."""
    payload = {**PERSONA_PAYLOAD, "sample_messages": ["same thing", "same thing", "Same Thing"]}
    res = await client.post("/personas", json=payload)
    assert res.status_code == 422
