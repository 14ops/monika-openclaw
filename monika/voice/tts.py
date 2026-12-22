"""
Text-to-Speech — Local Piper TTS.

Uses piper-tts for fast, lightweight speech synthesis.
Optional dependency — install with: pip install just-monika[voice]
"""

from __future__ import annotations

import logging
import subprocess
import tempfile
from pathlib import Path

logger = logging.getLogger(__name__)


class PiperTTS:
    """Local text-to-speech using Piper."""

    def __init__(self, model_path: str | None = None, voice: str = "fr_FR-siwis-medium"):
        self.model_path = model_path
        self.voice = voice
        self._use_subprocess = True

        # Try to detect piper binary
        try:
            result = subprocess.run(["piper", "--help"], capture_output=True, timeout=5)
            logger.info("Piper TTS available (subprocess mode), voice=%s", voice)
        except FileNotFoundError:
            # Try Python piper-tts package
            try:
                import piper  # noqa: F401
                self._use_subprocess = False
                logger.info("Piper TTS available (Python mode), voice=%s", voice)
            except ImportError:
                logger.warning("Piper TTS not found — TTS will be disabled")
                self._use_subprocess = True  # will fail gracefully on speak()

    def speak(self, text: str) -> str | None:
        """
        Synthesize text to a WAV file. Returns the file path, or None on failure.
        """
        if not text.strip():
            return None

        tmp = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
        tmp.close()

        try:
            if self._use_subprocess:
                return self._speak_subprocess(text, tmp.name)
            else:
                return self._speak_python(text, tmp.name)
        except Exception as e:
            logger.warning("TTS synthesis failed: %s", e)
            Path(tmp.name).unlink(missing_ok=True)
            return None

    def _speak_subprocess(self, text: str, output_path: str) -> str:
        """Synthesize using piper CLI."""
        cmd = ["piper", "--output_file", output_path]
        if self.model_path:
            cmd.extend(["--model", self.model_path])
        else:
            cmd.extend(["--model", self.voice])

        result = subprocess.run(
            cmd,
            input=text.encode("utf-8"),
            capture_output=True,
            timeout=30,
        )
        if result.returncode != 0:
            raise RuntimeError(f"Piper failed: {result.stderr.decode()}")
        logger.debug("TTS synthesized %d chars to %s", len(text), output_path)
        return output_path

    def _speak_python(self, text: str, output_path: str) -> str:
        """Synthesize using piper Python bindings."""
        import wave

        from piper import PiperVoice

        voice = PiperVoice.load(self.model_path or self.voice)
        with wave.open(output_path, "wb") as wf:
            voice.synthesize(text, wf)
        logger.debug("TTS synthesized %d chars to %s", len(text), output_path)
        return output_path


def play_audio(path: str) -> None:
    """Play a WAV file through the default audio output."""
    try:
        import sounddevice as sd
        import numpy as np
        import wave

        with wave.open(path, "rb") as wf:
            data = np.frombuffer(wf.readframes(wf.getnframes()), dtype=np.int16)
            sd.play(data, samplerate=wf.getframerate())
            sd.wait()
    except ImportError:
        # Fallback to aplay on Linux
        try:
            subprocess.run(["aplay", path], capture_output=True, timeout=30)
        except FileNotFoundError:
            logger.warning("No audio playback available — install sounddevice or aplay")
