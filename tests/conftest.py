import os

# Auth settings have to be in place before anything imports app.config, because
# app.database resolves Settings at import time. A fixed secret keeps tokens
# reproducible across the run, and 4 bcrypt rounds keeps hashing off the
# critical path — the work factor is what makes real hashing slow, and every
# test that needs a user would otherwise pay for it.
os.environ.setdefault("JWT_SECRET_KEY", "test-secret-key-not-used-outside-the-suite")
os.environ.setdefault("BCRYPT_ROUNDS", "4")
os.environ.setdefault("APP_ENV", "development")

from collections.abc import AsyncIterator  # noqa: E402

import pytest_asyncio  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from httpx import ASGITransport, AsyncClient  # noqa: E402
from sqlalchemy.ext.asyncio import (  # noqa: E402
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.auth.security import create_access_token, hash_password  # noqa: E402
from app.database import Base, get_db  # noqa: E402
from app.main import create_app  # noqa: E402
from app.models.user import User  # noqa: E402
from app.services.llm_client import MockLLMClient, get_llm_client  # noqa: E402

# Long enough and odd enough to satisfy the registration policy, so the same
# constant works for direct inserts and for real /auth/register calls.
TEST_PASSWORD = "correct-horse-staple-42"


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


# ------------------------------------------------------------------- accounts
@pytest_asyncio.fixture
async def user_factory(session_factory):
    """Insert users directly, bypassing /auth/register.

    Tests that care about registration exercise the endpoint; everything else
    just needs an account to exist, and going through HTTP for that would make
    the intent of each test harder to read.
    """

    async def make_user(
        *,
        username: str = "tester",
        email: str | None = None,
        password: str = TEST_PASSWORD,
        is_admin: bool = False,
        is_active: bool = True,
    ) -> User:
        async with session_factory() as db:
            user = User(
                email=email or f"{username}@example.com",
                username=username,
                hashed_password=hash_password(password),
                is_admin=is_admin,
                is_active=is_active,
            )
            db.add(user)
            await db.commit()
            await db.refresh(user)
            return user

    return make_user


@pytest_asyncio.fixture
async def user(user_factory) -> User:
    """The ordinary (non-admin) account `client` acts as."""
    return await user_factory()


def auth_headers(user: User) -> dict[str, str]:
    """A bearer header for `user`, signed the same way /auth/login signs one."""
    issued = create_access_token(user_id=user.id, is_admin=user.is_admin)
    return {"Authorization": f"Bearer {issued.token}"}


@pytest_asyncio.fixture
async def client(app, user) -> AsyncIterator[AsyncClient]:
    """Authenticated client. Every protected route expects one of these."""
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", headers=auth_headers(user)
    ) as ac:
        yield ac


@pytest_asyncio.fixture
async def anon_client(app) -> AsyncIterator[AsyncClient]:
    """Client with no credentials — for the auth endpoints and 401 checks."""
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest_asyncio.fixture
async def other_client(app, user_factory) -> AsyncIterator[AsyncClient]:
    """A second, unrelated account — for cross-user isolation checks."""
    other = await user_factory(username="intruder")
    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", headers=auth_headers(other)
    ) as ac:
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
