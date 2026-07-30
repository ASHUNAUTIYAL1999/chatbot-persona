"""Application settings loaded from environment variables / .env file."""
import logging
import secrets
from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

logger = logging.getLogger(__name__)

PRODUCTION_ENVS = frozenset({"prod", "production", "staging"})


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        protected_namespaces=(),  # allow the MODEL_NAME field
    )

    app_name: str = "Human Persona Chatbot"

    # "development" | "production". Only affects how strict the auth config is:
    # a production boot refuses to run on defaults that are fine locally.
    app_env: str = "development"

    # Database — swapping to Postgres is a one-line config change:
    # DB_URL=postgresql+asyncpg://user:pass@host:5432/chatbot
    db_url: str = "sqlite+aiosqlite:///./chatbot.db"

    # LLM
    llm_provider: str = "anthropic"  # "anthropic" | "bedrock" | "groq" | "mock"
    llm_api_key: str = ""
    model_name: str = "claude-opus-4-8"

    # Groq (llm_provider="groq") — OpenAI-compatible API key; set MODEL_NAME to a
    # Groq model, e.g. "llama-3.3-70b-versatile".
    groq_api_key: str = ""

    # Amazon Bedrock (llm_provider="bedrock") — a Bedrock API key used as a
    # bearer token, plus the region of your Bedrock endpoint.
    aws_bearer_token_bedrock: str = ""
    aws_region: str = "us-east-1"
    # Current Claude models (Opus 4.7/4.8, Sonnet 5, Fable 5) reject sampling
    # params; the Anthropic client drops temperature for those automatically.
    llm_temperature: float | None = 0.9
    llm_max_tokens: int = 300

    # --- Voice ---
    # Which speech engines the browser should use. "web-speech" is the built-in
    # Web Speech API: no keys, no audio leaves the machine. Other values name an
    # adapter registered in app/static/voice/engines/ (deepgram, elevenlabs,
    # whisper, ...), so moving to a hosted provider is a config change here
    # rather than a UI change.
    voice_stt_engine: str = "web-speech"
    voice_tts_engine: str = "web-speech"
    voice_language: str = "en-US"

    # Stop recording this long after the user stops talking.
    voice_silence_ms: int = 1500
    # Give up if no speech is detected at all after starting.
    voice_no_speech_ms: int = 7000
    # Hard ceiling on one recognition session, so a hot mic can't run forever.
    voice_max_session_ms: int = 60000

    # Send automatically when silence ends a push-to-talk dictation. Off by
    # default so the transcript can be edited first; hands-free mode turns it
    # on regardless, because there is no keyboard in that loop.
    voice_auto_send: bool = False
    # Whether replies are read aloud before the user touches the toggle.
    voice_output_enabled: bool = True

    # --- Auth / JWT ---
    # HS256 signing secret. Generate one with:
    #   python -c "import secrets; print(secrets.token_urlsafe(64))"
    # Left empty, development mints a random per-process key (every restart
    # invalidates outstanding tokens) and production refuses to boot — an
    # attacker who can guess the secret can mint tokens for any account.
    jwt_secret_key: str = ""
    jwt_algorithm: str = "HS256"
    # Short-lived by design: there is no refresh token, and the denylist only
    # has to remember revoked tokens until they expire on their own.
    access_token_expire_minutes: int = 60
    # Recorded as `iss` and required on the way back in, so a token minted by
    # another service that happens to share the secret is still rejected.
    jwt_issuer: str = "persona-chatbot"

    # bcrypt work factor. 12 is ~0.25s per hash on current hardware: slow
    # enough to matter for offline cracking, fast enough for a login request.
    bcrypt_rounds: int = 12

    # Brute-force throttle for /auth/login and /auth/register. In-process only
    # — see app/auth/rate_limit.py for what that means behind >1 worker.
    login_max_attempts: int = 10
    login_attempt_window_seconds: int = 300

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in PRODUCTION_ENVS

    @model_validator(mode="after")
    def _require_signing_secret(self) -> "Settings":
        """Fail loudly in production, degrade usefully in development."""
        if self.access_token_expire_minutes < 1:
            raise ValueError("ACCESS_TOKEN_EXPIRE_MINUTES must be at least 1")
        if not 4 <= self.bcrypt_rounds <= 16:
            raise ValueError("BCRYPT_ROUNDS must be between 4 and 16")
        if self.jwt_secret_key:
            if self.is_production and len(self.jwt_secret_key) < 32:
                raise ValueError(
                    "JWT_SECRET_KEY must be at least 32 characters in production"
                )
            return self
        if self.is_production:
            raise ValueError(
                f"JWT_SECRET_KEY must be set when APP_ENV={self.app_env!r}. "
                'Generate one with: python -c "import secrets; '
                'print(secrets.token_urlsafe(64))"'
            )
        self.jwt_secret_key = secrets.token_urlsafe(64)
        logger.warning(
            "JWT_SECRET_KEY is not set — generated an ephemeral development key. "
            "Every restart invalidates existing tokens. Set JWT_SECRET_KEY in .env."
        )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
