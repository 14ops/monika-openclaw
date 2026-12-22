"""OLED, LED ring and button for the desk companion.

Revived from firmware/v1_python_archive (display.py, leds.py) with two changes:
- LEDs are driven over SPI (spidev) because rpi_ws281x does not run on the
  RK3588 in the Orange Pi 5.
- The button is read with gpiod v2. A short press is "talk" or "yes". A long
  press toggles the software mic mute.

Every device falls back to a log-only mock when its library or bus is
missing, so the text REPL and tests run on any machine.
"""

from __future__ import annotations

import enum
import logging
import threading
import time
from typing import Callable

log = logging.getLogger(__name__)


class DeskState(str, enum.Enum):
    IDLE = "idle"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    WAITING_YES = "waiting_yes"
    MUTED = "muted"
    ERROR = "error"


STATE_TEXT = {
    DeskState.IDLE: "Say hey jarvis",
    DeskState.LISTENING: "Listening...",
    DeskState.THINKING: "Thinking...",
    DeskState.SPEAKING: "",
    DeskState.WAITING_YES: "Press to confirm",
    DeskState.MUTED: "MIC OFF",
    DeskState.ERROR: "Something broke",
}

# (r, g, b), kept dim so the ring is not blinding on a desk.
STATE_COLORS = {
    DeskState.IDLE: (0, 0, 0),
    DeskState.LISTENING: (0, 40, 60),
    DeskState.THINKING: (40, 0, 60),
    DeskState.SPEAKING: (60, 20, 40),
    DeskState.WAITING_YES: (60, 40, 0),
    DeskState.MUTED: (60, 0, 0),
    DeskState.ERROR: (80, 0, 0),
}


# ── LEDs (WS2812B over SPI) ───────────────────────────────────────────────────

SPI_HZ = 2_400_000  # 3 SPI bits per WS2812 bit -> 800 kHz data rate
_RESET_BYTES = 30   # > 50 us low at 2.4 MHz


def encode_ws2812(colors: list[tuple[int, int, int]]) -> bytes:
    """Encode RGB colors as an SPI byte stream for WS2812B.

    Each data bit becomes 3 SPI bits: 1 -> 110, 0 -> 100. Colors go out in
    GRB order, most significant bit first, followed by a low reset period.
    """
    bits = 0
    nbits = 0
    for r, g, b in colors:
        for byte in (g, r, b):
            for i in range(7, -1, -1):
                bits = (bits << 3) | (0b110 if (byte >> i) & 1 else 0b100)
                nbits += 3
    out = bits.to_bytes(nbits // 8, "big") if nbits else b""
    return out + bytes(_RESET_BYTES)


class StatusLEDs:
    def __init__(self, count: int = 12, bus: int = 0, device: int = 0, spi=None):
        self.count = count
        self.spi = spi
        if self.spi is None:
            try:
                import spidev

                self.spi = spidev.SpiDev()
                self.spi.open(bus, device)
                self.spi.max_speed_hz = SPI_HZ
                self.spi.mode = 0
            except Exception as e:  # no spidev or no /dev/spidevX.Y
                log.info("LEDs in mock mode (%s)", type(e).__name__)
                self.spi = None

    def show(self, state: DeskState) -> None:
        self.fill(STATE_COLORS.get(state, (0, 0, 0)))

    def fill(self, color: tuple[int, int, int]) -> None:
        data = encode_ws2812([color] * self.count)
        if self.spi is None:
            log.debug("LED fill %s", color)
            return
        self.spi.writebytes2(data)

    def off(self) -> None:
        self.fill((0, 0, 0))


# ── OLED (SSD1306 on I2C) ─────────────────────────────────────────────────────

class StatusOLED:
    def __init__(self, port: int = 1, address: int = 0x3C, device=None):
        self.device = device
        self.last: tuple[DeskState, str] | None = None
        if self.device is None:
            try:
                from luma.core.interface.serial import i2c
                from luma.oled.device import ssd1306

                self.device = ssd1306(i2c(port=port, address=address), width=128, height=64)
            except Exception as e:
                log.info("OLED in mock mode (%s)", type(e).__name__)
                self.device = None

    def show(self, state: DeskState, line: str = "") -> None:
        text = line or STATE_TEXT.get(state, "")
        self.last = (state, text)
        if self.device is None:
            log.debug("OLED %s: %s", state.value, text)
            return
        from luma.core.render import canvas

        with canvas(self.device) as draw:
            draw.text((0, 0), "MONIKA", fill="white")
            if state is DeskState.MUTED:
                draw.rectangle((0, 14, 127, 30), outline="white", fill="white")
                draw.text((40, 17), "MIC OFF", fill="black")
            for i, chunk in enumerate(_wrap(text, 21)[:3]):
                draw.text((0, 34 + i * 10), chunk, fill="white")


def _wrap(text: str, width: int) -> list[str]:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if len(cur) + len(w) + 1 > width and cur:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return lines


# ── Button ────────────────────────────────────────────────────────────────────

class ButtonEvent(str, enum.Enum):
    SHORT = "short"
    LONG = "long"


class ButtonEventDetector:
    """Turn raw pressed/released samples into SHORT and LONG events.

    LONG fires once while the button is still held, so the mute toggles
    without waiting for release. Presses shorter than the debounce time
    are ignored.
    """

    def __init__(self, long_seconds: float = 1.5, debounce_seconds: float = 0.03,
                 clock: Callable[[], float] = time.monotonic):
        self.long_seconds = long_seconds
        self.debounce = debounce_seconds
        self.clock = clock
        self._down_at: float | None = None
        self._long_sent = False

    def update(self, pressed: bool) -> ButtonEvent | None:
        now = self.clock()
        if pressed:
            if self._down_at is None:
                self._down_at, self._long_sent = now, False
                return None
            if not self._long_sent and now - self._down_at >= self.long_seconds:
                self._long_sent = True
                return ButtonEvent.LONG
            return None
        if self._down_at is None:
            return None
        held = now - self._down_at
        long_sent = self._long_sent
        self._down_at = None
        if long_sent or held < self.debounce:
            return None
        return ButtonEvent.SHORT


class GpioButton:
    """Poll one GPIO line (active low, pull-up) with gpiod v2 in a thread."""

    def __init__(self, chip: str, line: int, detector: ButtonEventDetector,
                 on_event: Callable[[ButtonEvent], None], poll_seconds: float = 0.01):
        self.chip, self.line = chip, line
        self.detector = detector
        self.on_event = on_event
        self.poll = poll_seconds
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> bool:
        try:
            import gpiod
            from gpiod.line import Bias, Direction, Value

            request = gpiod.request_lines(
                self.chip, consumer="monika-desk",
                config={self.line: gpiod.LineSettings(direction=Direction.INPUT, bias=Bias.PULL_UP)},
            )
        except Exception as e:
            log.info("Button in mock mode (%s)", type(e).__name__)
            return False

        def loop():
            with request:
                while not self._stop.is_set():
                    pressed = request.get_value(self.line) == Value.INACTIVE
                    event = self.detector.update(pressed)
                    if event:
                        self.on_event(event)
                    time.sleep(self.poll)

        self._thread = threading.Thread(target=loop, name="button", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        self._stop.set()
