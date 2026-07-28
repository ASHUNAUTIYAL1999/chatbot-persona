from collections.abc import AsyncIterator

import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.database import Base, get_db
from app.main import create_app
from app.services.llm_client import MockLLMClient, get_llm_client


@pytest_asyncio.fixture
async def db_engine():
    engine = create_async_engine(
        "sqlite+aiosqlite://",
        poolclass=StaticPool,
        connect_args={"check_same_thread": False},
    )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()


@pytest_asyncio.fixture
async def session_factory(db_engine):
    return async_sessionmaker(db_engine, class_=AsyncSession, expire_on_commit=False)


@pytest_asyncio.fixture
async def db_session(session_factory) -> AsyncIterator[AsyncSession]:
    async with session_factory() as session:
        yield session


@pytest_asyncio.fixture
def mock_llm() -> MockLLMClient:
    return MockLLMClient(
        stream_chunks=["hey! ", "long day, ", "how was yours?"],
        complete_response="[]",
    )


@pytest_asyncio.fixture
async def app(session_factory, mock_llm) -> FastAPI:
    """App wired to an in-memory DB and a mock LLM (lifespan not run)."""
    test_app = create_app()
    test_app.state.llm_client = mock_llm
    test_app.state.session_factory = session_factory

    async def override_get_db() -> AsyncIterator[AsyncSession]:
        async with session_factory() as session:
            yield session

    test_app.dependency_overrides[get_db] = override_get_db
    test_app.dependency_overrides[get_llm_client] = lambda: mock_llm
    return test_app


@pytest_asyncio.fixture
async def client(app) -> AsyncIterator[AsyncClient]:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


PERSONA_PAYLOAD = {
    "name": "Maya",
    "age": 27,
    "background": "Barista in Lisbon finishing an illustration degree.",
    "personality_traits": ["sarcastic", "warm", "easily excited"],
    "speaking_style": "lowercase, lots of 'lol', drops punctuation",
    "typical_length": "short, 1-2 sentences",
    "interests": ["indie games", "specialty coffee", "cats"],
    "opinions": {"pineapple pizza": "genuinely great, will die on this hill"},
    "sample_messages": [
        "ngl that movie broke me a little lol",
        "waaait you did WHAT",
        "ok but consider: coffee first, decisions later",
    ],
    "conversation_habits": "asks lots of questions, remembers small details",
    "languages": "English, Portuguese",
}
