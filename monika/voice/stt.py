"""
Speech-to-Text — Local Whisper-based transcription.

Uses faster-whisper for efficient CPU inference.
Optional dependency — install with: pip install just-monika[voice]
"""

from __future__ import annotations

import logging
import tempfile
import wave
from pathlib import Path

logger = logging.getLogger(__name__)


class WhisperSTT:
    """Local speech-to-text using faster-whisper."""

    def __init__(self, model_size: str = "base", device: str = "cpu", language: str | None = "en"):
        from faster_whisper import WhisperModel

        self.model = WhisperModel(model_size, device=device, compute_type="int8")
        # "auto" (or None) lets Whisper detect the language.
        self.language = None if language in (None, "", "auto") else language
        logger.info("Whisper STT loaded: model=%s, device=%s", model_size, device)

    def transcribe(self, audio_path: str | Path) -> str:
        """Transcribe an audio file to text."""
        segments, info = self.model.transcribe(str(audio_path), language=self.language)
        text = " ".join(segment.text.strip() for segment in segments)
        logger.debug("Transcribed %.1fs audio: %s", info.duration, text[:80])
        return text

    def transcribe_bytes(self, audio_data: bytes, sample_rate: int = 16000) -> str:
        """Transcribe raw PCM audio bytes (16-bit mono)."""
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as f:
            tmp_path = f.name
            with wave.open(f, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)  # 16-bit
                wf.setframerate(sample_rate)
                wf.writeframes(audio_data)
        try:
            return self.transcribe(tmp_path)
        finally:
            Path(tmp_path).unlink(missing_ok=True)


def record_audio(
    duration_limit: float = 30.0,
    silence_threshold: float = 500.0,
    silence_duration: float = 1.5,
    sample_rate: int = 16000,
) -> str:
    """
    Record audio from microphone until silence is detected.
    Returns path to a temporary WAV file.

    Requires sounddevice — install with: pip install just-monika[voice]
    """
    import struct

    import numpy as np
    import sounddevice as sd

    logger.info("Recording... (speak now, silence to stop)")

    chunks: list[bytes] = []
    silent_frames = 0
    frames_per_chunk = int(sample_rate * 0.1)  # 100ms chunks
    silence_chunks_needed = int(silence_duration / 0.1)
    max_chunks = int(duration_limit / 0.1)

    for _ in range(max_chunks):
        audio = sd.rec(frames_per_chunk, samplerate=sample_rate, channels=1, dtype="int16")
        sd.wait()
        raw = audio.tobytes()
        chunks.append(raw)

        # RMS-based silence detection
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32)
        rms = np.sqrt(np.mean(samples**2))

        if rms < silence_threshold:
            silent_frames += 1
            if silent_frames >= silence_chunks_needed and len(chunks) > silence_chunks_needed:
                break
        else:
            silent_frames = 0

    logger.info("Recording stopped (%.1fs)", len(chunks) * 0.1)

    # Write to temp WAV
    tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    with wave.open(tmp.name, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"".join(chunks))
    tmp.close()
    return tmp.name
