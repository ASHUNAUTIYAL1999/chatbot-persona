from fastapi import APIRouter, Depends

from app.config import Settings, get_settings
from app.schemas.voice import VoiceConfigOut

router = APIRouter(prefix="/voice", tags=["voice"])


@router.get("/config", response_model=VoiceConfigOut)
async def get_voice_config(settings: Settings = Depends(get_settings)) -> VoiceConfigOut:
    """Tell the browser which speech engines to use and how to time them."""
    return VoiceConfigOut(
        stt_engine=settings.voice_stt_engine,
        tts_engine=settings.voice_tts_engine,
        language=settings.voice_language,
        silence_ms=settings.voice_silence_ms,
        no_speech_ms=settings.voice_no_speech_ms,
        max_session_ms=settings.voice_max_session_ms,
        auto_send=settings.voice_auto_send,
        output_enabled=settings.voice_output_enabled,
    )
