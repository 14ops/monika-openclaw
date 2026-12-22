# Voice Pipeline — Whisper STT + Piper TTS
# Optional: install with pip install just-monika[voice]

VOICE_AVAILABLE = False

try:
    from monika.voice.stt import WhisperSTT, record_audio  # noqa: F401
    from monika.voice.tts import PiperTTS, play_audio  # noqa: F401
    from monika.voice.pipeline import VoicePipeline  # noqa: F401

    VOICE_AVAILABLE = True
except ImportError:
    WhisperSTT = None  # type: ignore[assignment, misc]
    PiperTTS = None  # type: ignore[assignment, misc]
    VoicePipeline = None  # type: ignore[assignment, misc]

__all__ = ["WhisperSTT", "PiperTTS", "VoicePipeline", "VOICE_AVAILABLE", "record_audio", "play_audio"]
