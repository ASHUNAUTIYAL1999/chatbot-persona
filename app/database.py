"""Async SQLAlchemy engine, session factory and FastAPI dependency."""
from collections.abc import AsyncIterator

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from app.config import get_settings


class Base(DeclarativeBase):
    pass


settings = get_settings()

engine = create_async_engine(settings.db_url, echo=False)

SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def get_db() -> AsyncIterator[AsyncSession]:
    """Per-request database session (override this dependency in tests)."""
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    """Create tables on startup (dev convenience; use migrations in prod).

    NOTE: `create_all` only creates missing *tables* — it never alters an
    existing one. A database created before the auth tables existed will not
    gain `conversations.user_id`; delete the SQLite file or run a migration.
    """
    # Import for the side effect of registering every mapper on Base.metadata,
    # so a table is never skipped just because no router imported its model yet.
    import app.models  # noqa: F401

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
