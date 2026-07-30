"""Request/response contracts for the auth endpoints.

The validation here is the only thing standing between the outside world and
the password hasher, so it does three jobs: normalise (so "Maya@X.com  " and
"maya@x.com" are one account), enforce the password policy in one auditable
place, and make sure nothing that could echo a secret ever appears on an
outbound model — `UserOut` has no password field at all, so a response cannot
leak one by accident.
"""
from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Final

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from app.auth.security import BCRYPT_MAX_PASSWORD_BYTES

MIN_PASSWORD_LENGTH: Final = 10
USERNAME_MIN_LENGTH: Final = 3
USERNAME_MAX_LENGTH: Final = 50

# Length is the property that actually resists guessing, so the policy is
# length-first (as NIST SP 800-63B recommends) plus a refusal of the handful of
# passwords that appear at the top of every breach corpus. A long list belongs
# in a real breached-password service, not in source.
COMMON_PASSWORDS: Final = frozenset(
    {
        "password",
        "password1",
        "password123",
        "password1234",
        "passw0rd123",
        "123456789",
        "1234567890",
        "12345678910",
        "qwertyuiop",
        "qwerty12345",
        "letmein123",
        "iloveyou123",
        "admin12345",
        "administrator",
        "welcome123",
        "changeme123",
        "secret1234",
        "football123",
        "monkey12345",
        "abc123456789",
    }
)

_USERNAME_EXTRA_CHARS: Final = frozenset("._-")


class UserCreate(BaseModel):
    """Registration payload."""

    email: EmailStr = Field(
        description="Login address. Stored lower-cased; must be unique.",
        max_length=320,
    )
    username: str = Field(
        min_length=USERNAME_MIN_LENGTH,
        max_length=USERNAME_MAX_LENGTH,
        description=(
            "Display handle, also usable to log in. Letters, digits, '.', '_' and "
            "'-'; stored lower-cased and must be unique."
        ),
    )
    password: str = Field(
        min_length=MIN_PASSWORD_LENGTH,
        # Characters, not bytes — the byte ceiling is checked separately, since
        # one emoji is four bytes and would otherwise slip past a length check.
        max_length=BCRYPT_MAX_PASSWORD_BYTES,
        description=(
            f"At least {MIN_PASSWORD_LENGTH} characters and at most "
            f"{BCRYPT_MAX_PASSWORD_BYTES} bytes (a bcrypt limit)."
        ),
    )

    @field_validator("email")
    @classmethod
    def normalise_email(cls, v: str) -> str:
        return v.strip().lower()

    @field_validator("username")
    @classmethod
    def normalise_username(cls, v: str) -> str:
        username = v.strip().lower()
        if not username:
            raise ValueError("username cannot be blank")
        if not username[0].isalnum():
            raise ValueError("username must start with a letter or digit")
        invalid = {c for c in username if not c.isalnum() and c not in _USERNAME_EXTRA_CHARS}
        if invalid:
            raise ValueError(
                "username may only contain letters, digits, '.', '_' and '-' "
                f"(found: {''.join(sorted(invalid))})"
            )
        if "@" in username:  # pragma: no cover — covered by the check above
            raise ValueError("username cannot contain '@'")
        return username

    @field_validator("password")
    @classmethod
    def check_password_strength(cls, v: str) -> str:
        # NFKC first so a password typed with full-width or composed characters
        # hashes identically to the visually identical one typed next time.
        password = unicodedata.normalize("NFKC", v)
        if len(password.encode("utf-8")) > BCRYPT_MAX_PASSWORD_BYTES:
            raise ValueError(
                f"password must be at most {BCRYPT_MAX_PASSWORD_BYTES} bytes long"
            )
        if not password.strip():
            raise ValueError("password cannot be only whitespace")
        if password.lower() in COMMON_PASSWORDS:
            raise ValueError("password is too common — choose something less guessable")
        if len(set(password)) < 4:
            raise ValueError("password must use at least 4 distinct characters")
        return password

    @model_validator(mode="after")
    def password_is_not_the_identity(self) -> UserCreate:
        """Reject the password that is just the account name again.

        A password equal to the username or email is the one guess an attacker
        who knows the account is guaranteed to try first.
        """
        local_part = self.email.split("@", 1)[0]
        if self.password.lower() in {self.username, self.email, local_part.lower()}:
            raise ValueError("password must not be your username or email address")
        return self


class UserOut(BaseModel):
    """A user as returned to clients. Never carries the password digest."""

    model_config = ConfigDict(from_attributes=True)

    id: str
    email: EmailStr
    username: str
    is_active: bool
    is_admin: bool
    created_at: datetime
    last_login_at: datetime | None = None


class LoginRequest(BaseModel):
    """JSON login for the browser client.

    One `identifier` field rather than separate email/username fields: users
    type whichever they remember, and the server can tell them apart by the '@'.
    """

    identifier: str = Field(
        min_length=1,
        max_length=320,
        description="Email address or username.",
    )
    password: str = Field(min_length=1, max_length=BCRYPT_MAX_PASSWORD_BYTES)

    @field_validator("identifier")
    @classmethod
    def normalise_identifier(cls, v: str) -> str:
        return v.strip().lower()

    @field_validator("password")
    @classmethod
    def normalise_password(cls, v: str) -> str:
        # Must match the normalisation applied at registration or a correct
        # password typed the same way twice could fail to verify.
        return unicodedata.normalize("NFKC", v)


class TokenOut(BaseModel):
    """An issued access token, in the shape OAuth2 clients expect.

    The user record rides along so a freshly logged-in client does not need a
    second round trip to `/auth/me` to know who it is.
    """

    access_token: str
    token_type: str = "bearer"
    expires_in: int = Field(description="Seconds until the token expires.")
    expires_at: datetime
    user: UserOut


class ActionResult(BaseModel):
    """Plain acknowledgement for endpoints with nothing to return."""

    detail: str
