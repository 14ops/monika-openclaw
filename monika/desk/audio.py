"""Mic capture, end-of-speech detection, wake word and playback.

Pure logic (rms_int16, capture_utterance) has no hardware imports so it is
unit-tested. AlsaMic and OpenWakeWordDetector import their libraries lazily.
"""

from __future__ import annotations

import logging
import math
import subprocess
import wave
from array import array
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)

RATE = 16000
FRAME_SAMPLES = 1280          # 80 ms, the frame size openWakeWord expects
FRAME_BYTES = FRAME_SAMPLES * 2
FRAME_SECONDS = FRAME_SAMPLES / RATE


def rms_int16(frame: bytes) -> float:
    """Root mean square of 16-bit little-endian mono PCM."""
    samples = array("h")
    samples.frombytes(frame[: len(frame) - len(frame) % 2])
    if not samples:
        return 0.0
    return math.sqrt(sum(s * s for s in samples) / len(samples))


def capture_utterance(
    read_frame: Callable[[], bytes],
    *,
    rms_threshold: float = 500,
    silence_seconds: float = 1.2,
    start_timeout_seconds: float = 5.0,
    max_seconds: float = 12.0,
    should_stop: Callable[[], bool] | None = None,
) -> bytes:
    """Record one utterance and return its PCM, or b"" if nobody spoke.

    Waits up to start_timeout_seconds for speech, then records until
    silence_seconds of quiet or max_seconds total. should_stop (the mute
    switch) ends capture early and drops the audio.
    """
    # Count frames, not float seconds, so 0.08 s steps do not drift.
    silence_frames = max(1, round(silence_seconds / FRAME_SECONDS))
    start_frames = max(1, round(start_timeout_seconds / FRAME_SECONDS))
    max_frames = max(1, round(max_seconds / FRAME_SECONDS))
    frames: list[bytes] = []
    started = False
    quiet = waited = 0
    while True:
        if should_stop and should_stop():
            return b""
        frame = read_frame()
        if not frame:
            break
        loud = rms_int16(frame) >= rms_threshold
        if not started:
            waited += 1
            if loud:
                started = True
                frames.append(frame)
            elif waited >= start_frames:
                return b""
            continue
        frames.append(frame)
        quiet = 0 if loud else quiet + 1
        if quiet >= silence_frames or len(frames) >= max_frames:
            break
    return b"".join(frames)


def write_wav(pcm: bytes, path: Path | str, rate: int = RATE) -> str:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return str(path)


class AlsaMic:
    """ALSA capture that always returns exactly one 80 ms frame."""

    def __init__(self, device: str = "plughw:1,0"):
        import alsaaudio

        self.pcm = alsaaudio.PCM(
            alsaaudio.PCM_CAPTURE, alsaaudio.PCM_NORMAL, device=device,
            channels=1, rate=RATE, format=alsaaudio.PCM_FORMAT_S16_LE, periodsize=FRAME_SAMPLES,
        )
        self._buf = b""

    def read_frame(self) -> bytes:
        while len(self._buf) < FRAME_BYTES:
            length, data = self.pcm.read()
            if length > 0:
                self._buf += data
        frame, self._buf = self._buf[:FRAME_BYTES], self._buf[FRAME_BYTES:]
        return frame

    def flush(self) -> None:
        self._buf = b""


class OpenWakeWordDetector:
    """Stock openWakeWord model. Default "hey_jarvis" until a custom one is trained."""

    def __init__(self, model_name: str = "hey_jarvis", threshold: float = 0.5):
        import numpy as np
        from openwakeword.model import Model

        self._np = np
        self.model = Model(wakeword_models=[model_name], inference_framework="onnx")
        self.threshold = threshold

    def is_wake(self, frame: bytes) -> bool:
        scores = self.model.predict(self._np.frombuffer(frame, dtype=self._np.int16))
        return any(score >= self.threshold for score in scores.values())

    def reset(self) -> None:
        self.model.reset()


def play_wav(path: str, device: str = "plughw:2,0") -> None:
    subprocess.run(["aplay", "-q", "-D", device, path], check=False, timeout=60)
