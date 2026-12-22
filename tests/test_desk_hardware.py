"""LED encoding, button events, OLED/LED mock fallback, audio capture logic."""

from array import array
from unittest.mock import MagicMock

from monika.desk.audio import FRAME_BYTES, capture_utterance, rms_int16
from monika.desk.hardware import (
    ButtonEvent,
    ButtonEventDetector,
    DeskState,
    StatusLEDs,
    StatusOLED,
    encode_ws2812,
)


def test_ws2812_encoding_bits_and_order():
    data = encode_ws2812([(0x00, 0xFF, 0x01)])  # r, g, b -> sent as g, r, b
    payload = data[:9]  # 24 bits * 3 = 72 SPI bits = 9 bytes
    bits = bin(int.from_bytes(payload, "big"))[2:].zfill(72)
    groups = [bits[i:i + 3] for i in range(0, 72, 3)]
    sent = "".join("1" if g == "110" else "0" for g in groups)
    assert set(groups) <= {"110", "100"}
    assert sent == "11111111" + "00000000" + "00000001"
    assert data[9:] == bytes(len(data) - 9), "reset tail is all low"


def test_leds_write_to_spi():
    spi = MagicMock()
    leds = StatusLEDs(count=12, spi=spi)
    leds.show(DeskState.MUTED)
    data = spi.writebytes2.call_args.args[0]
    assert len(data) == 12 * 9 + 30


def test_mock_devices_do_not_crash():
    oled = StatusOLED(device=None)
    oled.device = None
    oled.show(DeskState.LISTENING)
    assert oled.last == (DeskState.LISTENING, "Listening...")
    leds = StatusLEDs(spi=None)
    leds.spi = None
    leds.show(DeskState.THINKING)


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


def test_short_press():
    c = Clock()
    d = ButtonEventDetector(long_seconds=1.5, clock=c)
    assert d.update(True) is None
    c.t = 0.2
    assert d.update(True) is None
    assert d.update(False) is ButtonEvent.SHORT


def test_long_press_fires_while_held_once():
    c = Clock()
    d = ButtonEventDetector(long_seconds=1.5, clock=c)
    d.update(True)
    c.t = 1.6
    assert d.update(True) is ButtonEvent.LONG
    c.t = 2.0
    assert d.update(True) is None
    assert d.update(False) is None


def test_bounce_ignored():
    c = Clock()
    d = ButtonEventDetector(clock=c)
    d.update(True)
    c.t = 0.01
    assert d.update(False) is None


def frame(level):
    return array("h", [level] * (FRAME_BYTES // 2)).tobytes()


def test_rms():
    assert rms_int16(frame(1000)) == 1000
    assert rms_int16(b"") == 0


def test_capture_stops_after_silence():
    frames = iter([frame(0)] * 3 + [frame(2000)] * 5 + [frame(0)] * 40)
    pcm = capture_utterance(lambda: next(frames), silence_seconds=0.8)
    # 5 loud frames + 10 quiet frames (0.8 s / 0.08 s)
    assert len(pcm) == 15 * FRAME_BYTES


def test_capture_returns_empty_when_nobody_speaks():
    frames = iter([frame(0)] * 200)
    assert capture_utterance(lambda: next(frames), start_timeout_seconds=1.0) == b""


def test_capture_max_length():
    frames = iter([frame(3000)] * 500)
    pcm = capture_utterance(lambda: next(frames), max_seconds=2.0)
    assert len(pcm) <= 27 * FRAME_BYTES


def test_capture_aborts_on_mute():
    frames = iter([frame(3000)] * 50)
    n = [0]

    def stop():
        n[0] += 1
        return n[0] > 3

    assert capture_utterance(lambda: next(frames), should_stop=stop) == b""
