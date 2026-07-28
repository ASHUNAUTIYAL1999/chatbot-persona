from pydantic import BaseModel


class VoiceConfigOut(BaseModel):
    """Voice settings handed to the browser at startup.

    The client asks the server which speech engines to load instead of hardcoding
    them, so swapping the Web Speech API for a hosted provider is a deployment
    change rather than a frontend change.
    """

    stt_engine: str
    tts_engine: str
    language: str
    silence_ms: int
    no_speech_ms: int
    max_session_ms: int
    auto_send: bool
    output_enabled: bool
