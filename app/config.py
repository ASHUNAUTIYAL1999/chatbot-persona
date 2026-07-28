"""Application settings loaded from environment variables / .env file."""
from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        protected_namespaces=(),  # allow the MODEL_NAME field
    )

    app_name: str = "Human Persona Chatbot"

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


@lru_cache
def get_settings() -> Settings:
    return Settings()
