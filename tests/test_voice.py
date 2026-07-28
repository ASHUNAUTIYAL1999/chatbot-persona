"""The voice config endpoint is what lets the browser pick an engine at runtime."""
import pytest

from app.config import Settings


@pytest.mark.asyncio
async def test_voice_config_returns_defaults(client):
    res = await client.get("/voice/config")
    assert res.status_code == 200
    body = res.json()
    assert body["stt_engine"] == "web-speech"
    assert body["tts_engine"] == "web-speech"
    assert body["language"] == "en-US"
    assert body["output_enabled"] is True
    assert body["auto_send"] is False


@pytest.mark.asyncio
async def test_voice_config_exposes_every_timing_the_client_needs(client):
    """The client has no defaults of its own for these; a missing key breaks it."""
    body = (await client.get("/voice/config")).json()
    for key in ("silence_ms", "no_speech_ms", "max_session_ms"):
        assert isinstance(body[key], int) and body[key] > 0


def test_voice_engines_are_configurable_without_code_changes(monkeypatch):
    """Swapping providers must be an env change — that's the extensibility claim."""
    monkeypatch.setenv("VOICE_STT_ENGINE", "deepgram")
    monkeypatch.setenv("VOICE_TTS_ENGINE", "elevenlabs")
    settings = Settings(_env_file=None)
    assert settings.voice_stt_engine == "deepgram"
    assert settings.voice_tts_engine == "elevenlabs"
