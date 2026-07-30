"""Tests for registration, login, token validation, logout and isolation.

Organised by what an attacker would try rather than by endpoint: the point of
most of these is not that the happy path works but that the failure paths fail
in the specific way that makes them safe — one indistinguishable error for every
bad-credential case, no cross-user reads, no token that outlives a logout.
"""
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.auth import security
from app.config import get_settings
from app.models.persona import Persona
from app.models.revoked_token import RevokedToken
from app.models.user import User
from app.routers import auth as auth_router
from app.services import auth_service
from tests.conftest import PERSONA_PAYLOAD, TEST_PASSWORD, auth_headers

REGISTRATION = {
    "email": "maya@example.com",
    "username": "maya",
    "password": "lisbon-coffee-first-42",
}


@pytest.fixture(autouse=True)
def reset_rate_limits():
    """The throttles are module-level, so they outlive a single test."""
    auth_router._login_limiter.clear()
    auth_router._registration_limiter.clear()
    yield
    auth_router._login_limiter.clear()
    auth_router._registration_limiter.clear()


def encode_raw(payload: dict, *, secret: str | None = None) -> str:
    """Hand-build a token, for the claims a legitimate mint would never produce."""
    settings = get_settings()
    return jwt.encode(
        payload, secret or settings.jwt_secret_key, algorithm=settings.jwt_algorithm
    )


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


# ------------------------------------------------------------- registration
async def test_register_creates_an_account(anon_client):
    res = await anon_client.post("/auth/register", json=REGISTRATION)
    assert res.status_code == 201
    body = res.json()
    assert body["email"] == "maya@example.com"
    assert body["username"] == "maya"
    assert body["is_active"] is True
    # Nothing password-shaped may ever appear on the way out.
    assert "password" not in body
    assert "hashed_password" not in body


async def test_register_stores_only_a_hash(anon_client, db_session):
    await anon_client.post("/auth/register", json=REGISTRATION)

    user = await db_session.scalar(select(User).where(User.username == "maya"))
    assert user is not None
    assert user.hashed_password != REGISTRATION["password"]
    assert user.hashed_password.startswith("$2b$")
    assert security.verify_password(REGISTRATION["password"], user.hashed_password)


async def test_register_normalises_email_and_username(anon_client):
    res = await anon_client.post(
        "/auth/register",
        json={**REGISTRATION, "email": "  MAYA@Example.COM ", "username": " MaYa "},
    )
    assert res.status_code == 201
    assert res.json()["email"] == "maya@example.com"
    assert res.json()["username"] == "maya"


async def test_register_rejects_a_duplicate_email(anon_client):
    await anon_client.post("/auth/register", json=REGISTRATION)
    res = await anon_client.post(
        "/auth/register", json={**REGISTRATION, "username": "maya2"}
    )
    assert res.status_code == 409
    assert "email" in res.json()["detail"].lower()


async def test_register_rejects_a_duplicate_username_case_insensitively(anon_client):
    await anon_client.post("/auth/register", json=REGISTRATION)
    res = await anon_client.post(
        "/auth/register",
        json={**REGISTRATION, "email": "other@example.com", "username": "MAYA"},
    )
    assert res.status_code == 409
    assert "username" in res.json()["detail"].lower()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("password", "short"),  # under the length floor
        ("password", "password123"),  # in the common-password list
        ("password", "aaaaaaaaaaaaaa"),  # not enough distinct characters
        ("password", "x" * 80),  # past bcrypt's 72-byte ceiling
        ("username", "ma"),  # too short
        ("username", "maya!"),  # illegal character
        ("username", "_maya"),  # must start alphanumeric
        ("username", "maya@example.com"),  # would collide with the email column
        ("email", "not-an-email"),
    ],
)
async def test_register_rejects_bad_input(anon_client, field, value):
    res = await anon_client.post("/auth/register", json={**REGISTRATION, field: value})
    assert res.status_code == 422


async def test_register_rejects_password_equal_to_the_username(anon_client):
    res = await anon_client.post(
        "/auth/register",
        json={**REGISTRATION, "username": "mayamayamaya", "password": "mayamayamaya"},
    )
    assert res.status_code == 422


async def test_first_account_is_admin_and_the_next_is_not(anon_client):
    first = await anon_client.post("/auth/register", json=REGISTRATION)
    second = await anon_client.post(
        "/auth/register",
        json={"email": "yuki@example.com", "username": "yuki", "password": TEST_PASSWORD},
    )
    assert first.json()["is_admin"] is True
    assert second.json()["is_admin"] is False


# -------------------------------------------------------------------- login
async def test_login_with_email_then_username(anon_client, user):
    for identifier in (user.email, user.username):
        res = await anon_client.post(
            "/auth/login", json={"identifier": identifier, "password": TEST_PASSWORD}
        )
        assert res.status_code == 200, identifier
        body = res.json()
        assert body["token_type"] == "bearer"
        assert body["access_token"]
        assert body["expires_in"] > 0
        assert body["user"]["username"] == user.username


async def test_login_identifier_is_case_insensitive(anon_client, user):
    res = await anon_client.post(
        "/auth/login", json={"identifier": user.email.upper(), "password": TEST_PASSWORD}
    )
    assert res.status_code == 200


async def test_login_token_opens_a_protected_endpoint(anon_client, user):
    token = (
        await anon_client.post(
            "/auth/login", json={"identifier": user.username, "password": TEST_PASSWORD}
        )
    ).json()["access_token"]

    res = await anon_client.get("/personas", headers=bearer(token))
    assert res.status_code == 200


async def test_wrong_password_and_unknown_user_are_indistinguishable(anon_client, user):
    wrong = await anon_client.post(
        "/auth/login", json={"identifier": user.username, "password": "not-the-password"}
    )
    missing = await anon_client.post(
        "/auth/login", json={"identifier": "ghost", "password": "not-the-password"}
    )
    assert wrong.status_code == missing.status_code == 401
    # Same message, or the error itself tells an attacker which accounts exist.
    assert wrong.json()["detail"] == missing.json()["detail"]
    assert wrong.headers["www-authenticate"] == "Bearer"


async def test_deactivated_account_cannot_log_in(anon_client, user_factory):
    disabled = await user_factory(username="disabled", is_active=False)
    res = await anon_client.post(
        "/auth/login", json={"identifier": disabled.username, "password": TEST_PASSWORD}
    )
    assert res.status_code == 401


async def test_oauth2_form_login_works_for_the_docs_page(anon_client, user):
    res = await anon_client.post(
        "/auth/token", data={"username": user.email, "password": TEST_PASSWORD}
    )
    assert res.status_code == 200
    assert res.json()["access_token"]


async def test_repeated_failures_are_throttled(anon_client, user):
    settings = get_settings()
    payload = {"identifier": user.username, "password": "wrong-password"}
    for _ in range(settings.login_max_attempts):
        assert (await anon_client.post("/auth/login", json=payload)).status_code == 401

    blocked = await anon_client.post("/auth/login", json=payload)
    assert blocked.status_code == 429
    assert int(blocked.headers["retry-after"]) >= 1


async def test_a_successful_login_does_not_count_against_the_throttle(anon_client, user):
    good = {"identifier": user.username, "password": TEST_PASSWORD}
    for _ in range(get_settings().login_max_attempts + 5):
        assert (await anon_client.post("/auth/login", json=good)).status_code == 200


# --------------------------------------------------------- protected surface
@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/personas", None),
        ("post", "/personas", PERSONA_PAYLOAD),
        ("get", "/personas/anything", None),
        ("put", "/personas/anything", {"name": "x"}),
        ("delete", "/personas/anything", None),
        ("post", "/conversations", {"persona_id": "anything"}),
        ("get", "/conversations/anything/messages", None),
        ("post", "/chat/anything", {"message": "hi"}),
        ("get", "/voice/config", None),
        ("get", "/auth/me", None),
        ("post", "/auth/logout", None),
    ],
)
async def test_every_chat_endpoint_requires_a_token(anon_client, method, path, body):
    res = await getattr(anon_client, method)(path, **({"json": body} if body else {}))
    assert res.status_code == 401, f"{method.upper()} {path} was reachable anonymously"
    assert res.headers["www-authenticate"] == "Bearer"


async def test_the_page_itself_stays_public(anon_client):
    """The login form has to be reachable without a token."""
    assert (await anon_client.get("/")).status_code == 200
    assert (await anon_client.get("/static/auth.js")).status_code == 200


@pytest.mark.parametrize(
    "token",
    [
        "not-a-jwt",
        "",
        "a.b.c",
    ],
)
async def test_malformed_tokens_are_rejected(anon_client, token):
    res = await anon_client.get("/auth/me", headers=bearer(token))
    assert res.status_code == 401


async def test_token_signed_with_another_key_is_rejected(anon_client, user):
    settings = get_settings()
    forged = encode_raw(
        {
            "sub": user.id,
            "jti": "forged",
            "typ": "access",
            "iss": settings.jwt_issuer,
            "iat": 1_700_000_000,
            "nbf": 1_700_000_000,
            "exp": 4_000_000_000,
        },
        secret="a-different-signing-key-entirely",
    )
    res = await anon_client.get("/auth/me", headers=bearer(forged))
    assert res.status_code == 401


async def test_expired_token_says_so(anon_client, user):
    issued = security.create_access_token(
        user_id=user.id, expires_delta=timedelta(seconds=-10)
    )
    res = await anon_client.get("/auth/me", headers=bearer(issued.token))
    assert res.status_code == 401
    assert "expired" in res.json()["detail"].lower()


async def test_token_from_another_issuer_is_rejected(anon_client, user):
    now = 1_700_000_000
    token = encode_raw(
        {
            "sub": user.id,
            "jti": "x",
            "typ": "access",
            "iss": "some-other-service",
            "iat": now,
            "nbf": now,
            "exp": 4_000_000_000,
        }
    )
    assert (await anon_client.get("/auth/me", headers=bearer(token))).status_code == 401


async def test_a_non_access_token_cannot_be_used_for_access(anon_client, user):
    """A future refresh token must not double as an API credential."""
    settings = get_settings()
    now = 1_700_000_000
    token = encode_raw(
        {
            "sub": user.id,
            "jti": "x",
            "typ": "refresh",
            "iss": settings.jwt_issuer,
            "iat": now,
            "nbf": now,
            "exp": 4_000_000_000,
        }
    )
    res = await anon_client.get("/auth/me", headers=bearer(token))
    assert res.status_code == 401


async def test_token_for_a_deleted_account_is_rejected(anon_client, user, db_session):
    headers = auth_headers(user)
    assert (await anon_client.get("/auth/me", headers=headers)).status_code == 200

    await db_session.delete(await db_session.get(User, user.id))
    await db_session.commit()

    assert (await anon_client.get("/auth/me", headers=headers)).status_code == 401


async def test_deactivating_an_account_takes_effect_immediately(
    anon_client, user, db_session
):
    """The user row is re-read per request, so this needs no token expiry."""
    headers = auth_headers(user)
    assert (await anon_client.get("/auth/me", headers=headers)).status_code == 200

    stored = await db_session.get(User, user.id)
    stored.is_active = False
    await db_session.commit()

    res = await anon_client.get("/auth/me", headers=headers)
    assert res.status_code == 403
    assert "deactivated" in res.json()["detail"].lower()


async def test_me_returns_the_current_account(client, user):
    res = await client.get("/auth/me")
    assert res.status_code == 200
    assert res.json()["id"] == user.id
    assert "hashed_password" not in res.json()


# ------------------------------------------------------------------- logout
async def test_logout_revokes_the_token_immediately(anon_client, user):
    headers = auth_headers(user)
    assert (await anon_client.get("/auth/me", headers=headers)).status_code == 200

    res = await anon_client.post("/auth/logout", headers=headers)
    assert res.status_code == 200

    # Still perfectly signed and unexpired — and now refused anyway.
    after = await anon_client.get("/auth/me", headers=headers)
    assert after.status_code == 401
    assert "revoked" in after.json()["detail"].lower()


async def test_logout_does_not_affect_other_sessions(anon_client, user):
    laptop = auth_headers(user)
    phone = auth_headers(user)

    await anon_client.post("/auth/logout", headers=laptop)

    assert (await anon_client.get("/auth/me", headers=laptop)).status_code == 401
    assert (await anon_client.get("/auth/me", headers=phone)).status_code == 200


async def test_logging_out_twice_is_not_an_error(anon_client, user):
    headers = auth_headers(user)
    assert (await anon_client.post("/auth/logout", headers=headers)).status_code == 200
    # The second attempt fails as unauthenticated rather than as a server error.
    assert (await anon_client.post("/auth/logout", headers=headers)).status_code == 401


async def test_logout_purges_denylist_rows_for_expired_tokens(
    anon_client, user, db_session
):
    """Otherwise the table grows forever, one row per logout."""
    await auth_service.revoke_token(
        db_session,
        jti="long-since-expired",
        user_id=user.id,
        expires_at=datetime.now(timezone.utc) - timedelta(hours=2),
    )
    assert await db_session.get(RevokedToken, "long-since-expired") is not None

    await anon_client.post("/auth/logout", headers=auth_headers(user))

    db_session.expire_all()
    assert await db_session.get(RevokedToken, "long-since-expired") is None


# ------------------------------------------------------------- user isolation
async def test_conversations_are_invisible_to_other_users(client, other_client):
    persona = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()
    conversation = (
        await client.post("/conversations", json={"persona_id": persona["id"]})
    ).json()

    # The owner can read it.
    assert (
        await client.get(f"/conversations/{conversation['id']}/messages")
    ).status_code == 200

    # 404, not 403: a 403 would confirm the id exists and make guessing useful.
    assert (
        await other_client.get(f"/conversations/{conversation['id']}/messages")
    ).status_code == 404
    assert (
        await other_client.post(f"/chat/{conversation['id']}", json={"message": "hi"})
    ).status_code == 404


async def test_personas_are_shared_for_reading_but_not_for_editing(client, other_client):
    persona = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()

    # Readable — the persona library is shared, which is what makes the seeded
    # cast usable by everyone.
    assert (await other_client.get(f"/personas/{persona['id']}")).status_code == 200

    # Not editable or deletable: deleting cascades to the author's conversations.
    assert (
        await other_client.put(f"/personas/{persona['id']}", json={"name": "Hijacked"})
    ).status_code == 403
    assert (await other_client.delete(f"/personas/{persona['id']}")).status_code == 403

    # The author is still in charge of their own.
    assert (await client.delete(f"/personas/{persona['id']}")).status_code == 204


async def test_an_admin_can_edit_anyone_s_persona(app, client, user_factory):
    persona = (await client.post("/personas", json=PERSONA_PAYLOAD)).json()
    admin = await user_factory(username="root", is_admin=True)

    transport = ASGITransport(app=app)
    async with AsyncClient(
        transport=transport, base_url="http://test", headers=auth_headers(admin)
    ) as admin_client:
        res = await admin_client.put(
            f"/personas/{persona['id']}", json={"name": "Renamed by admin"}
        )
        assert res.status_code == 200
        assert res.json()["name"] == "Renamed by admin"


async def test_unowned_seed_personas_are_admin_only(client, db_session):
    """Seeded personas have no author, so an ordinary user must not delete one."""
    seeded = Persona(**PERSONA_PAYLOAD, created_by=None)
    db_session.add(seeded)
    await db_session.commit()

    assert (await client.get(f"/personas/{seeded.id}")).status_code == 200
    assert (await client.delete(f"/personas/{seeded.id}")).status_code == 403
