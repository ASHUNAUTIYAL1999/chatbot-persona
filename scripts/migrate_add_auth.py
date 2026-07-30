"""One-shot migration for a database created before authentication existed.

`init_db()` calls `create_all`, which adds missing *tables* but never alters an
existing one. So a database from before this change gets `users` and
`revoked_tokens` for free, and then fails every query touching
`conversations.user_id` — the column is in the model and not in the table.

This script closes that gap:

  1. creates any missing tables,
  2. adds `conversations.user_id` and `personas.created_by` if absent,
  3. hands every existing conversation to one owner account, since the column is
     NOT NULL and pre-auth conversations have no recorded author.

Run from the project root:

    python -m scripts.migrate_add_auth --email you@example.com --username you

It prints what it would change and asks nothing else; running it twice is safe
(each step checks first). It is deliberately not wired into startup: a schema
change that reassigns ownership of existing data should be a decision, not a
side effect of a deploy.

This is a stopgap for a project with no migration tool. Adding Alembic is the
real answer before there is production data worth protecting.
"""
import argparse
import asyncio
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import inspect, select, text, update  # noqa: E402

from app.auth.security import hash_password  # noqa: E402
from app.database import Base, SessionLocal, engine  # noqa: E402
from app.models.conversation import Conversation  # noqa: E402
from app.models.user import User  # noqa: E402
from app.schemas.auth import UserCreate  # noqa: E402

# (table, column, DDL type) — SQLite can add a nullable column in place, which
# is all that is needed here; the NOT NULL constraint lives in the model and is
# enforced by the ORM on every insert from now on.
NEW_COLUMNS = [
    ("conversations", "user_id", "VARCHAR(36)"),
    ("personas", "created_by", "VARCHAR(36)"),
]


async def existing_columns(conn, table: str) -> set[str]:
    def _inspect(sync_conn) -> set[str]:
        inspector = inspect(sync_conn)
        if table not in inspector.get_table_names():
            return set()
        return {col["name"] for col in inspector.get_columns(table)}

    return await conn.run_sync(_inspect)


async def add_missing_columns() -> list[str]:
    added = []
    async with engine.begin() as conn:
        for table, column, ddl_type in NEW_COLUMNS:
            columns = await existing_columns(conn, table)
            if not columns:
                print(f"skip     {table}.{column} — table does not exist yet")
                continue
            if column in columns:
                print(f"ok       {table}.{column} already present")
                continue
            await conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl_type}"))
            added.append(f"{table}.{column}")
            print(f"added    {table}.{column} {ddl_type}")
    return added


async def create_missing_tables() -> None:
    import app.models  # noqa: F401  — register every mapper

    async with engine.begin() as conn:
        before = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
        await conn.run_sync(Base.metadata.create_all)
        after = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    for table in sorted(after - before):
        print(f"created  table {table}")


async def ensure_owner(email: str, username: str, password: str | None) -> User:
    """Find or create the account that inherits the existing conversations.

    The password is resolved lazily: if you already registered through the app,
    this reuses that account and never asks for one. Prompting for a credential
    it is not going to use would just invite typing the wrong thing.
    """
    async with SessionLocal() as db:
        user = await db.scalar(select(User).where(User.email == email.lower()))
        if user is not None:
            print(f"ok       owner {user.username} already exists — reusing it")
            return user
        if not password:
            password = getpass.getpass(f"Password for the new account {username!r}: ")
        # Validate through the same schema the endpoint uses, so a password that
        # would be rejected at registration is rejected here too.
        payload = UserCreate(email=email, username=username, password=password)
        user = User(
            email=payload.email,
            username=payload.username,
            hashed_password=hash_password(payload.password),
            # Whoever runs the migration owns the pre-existing data, which makes
            # them the natural administrator.
            is_admin=True,
        )
        db.add(user)
        await db.commit()
        await db.refresh(user)
        print(f"created  owner {user.username} (admin)")
        return user


async def adopt_orphan_conversations(owner: User) -> int:
    async with SessionLocal() as db:
        result = await db.execute(
            update(Conversation)
            .where(Conversation.user_id.is_(None))
            .values(user_id=owner.id)
        )
        await db.commit()
        return result.rowcount or 0


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True, help="Email for the owner account.")
    parser.add_argument("--username", required=True, help="Username for the owner.")
    parser.add_argument(
        "--password",
        help=(
            "Password, only used if the account has to be created. Omit to be "
            "prompted (which keeps it out of shell history)."
        ),
    )
    args = parser.parse_args()

    print("--- tables ---")
    await create_missing_tables()
    print("--- columns ---")
    await add_missing_columns()
    print("--- owner ---")
    owner = await ensure_owner(args.email, args.username, args.password)
    print("--- existing data ---")
    adopted = await adopt_orphan_conversations(owner)
    print(f"assigned {adopted} conversation(s) to {owner.username}")
    print("\nDone. Existing personas stay unowned (admin-editable), like seeded ones.")

    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
