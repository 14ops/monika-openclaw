"""The voice loop: wake word or button, listen, think, speak, confirm.

All devices are injected, so the loop runs in tests with fake audio.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable

from monika.desk.agent import DeskAgent, DeskReply
from monika.desk.audio import capture_utterance
from monika.desk.hardware import ButtonEvent, DeskState

log = logging.getLogger(__name__)

DIDNT_CATCH = "Sorry, I didn't catch that."
CANCELLED = "Okay, I didn't do it."
BROKEN = "Something went wrong on my end. Try again in a bit."


class DeskRunner:
    def __init__(
        self,
        agent: DeskAgent,
        *,
        read_frame: Callable[[], bytes],
        is_wake: Callable[[bytes], bool],
        transcribe: Callable[[bytes], str],
        say: Callable[[str], None],
        oled=None,
        leds=None,
        confirm_window_seconds: float = 20.0,
        after_speaking: Callable[[], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        idle_sleep: float = 0.05,
    ):
        self.agent = agent
        self.read_frame = read_frame
        self.is_wake = is_wake
        self.transcribe = transcribe
        self._say = say
        self.oled = oled
        self.leds = leds
        self.confirm_window = confirm_window_seconds
        self.after_speaking = after_speaking
        self.clock = clock
        self.idle_sleep = idle_sleep
        self.buttons: queue.Queue[ButtonEvent] = queue.Queue()
        self.muted = threading.Event()
        self.state = DeskState.IDLE
        self.running = True

    # ── device helpers ────────────────────────────────────────────

    def press(self, event: ButtonEvent) -> None:
        """Called from the button thread."""
        self.buttons.put(event)

    def set_state(self, state: DeskState, line: str = "") -> None:
        if self.muted.is_set() and state is DeskState.IDLE:
            state = DeskState.MUTED
        self.state = state
        if self.oled:
            self.oled.show(state, line)
        if self.leds:
            self.leds.show(state)

    def say(self, text: str) -> None:
        if not text:
            return
        self.set_state(DeskState.SPEAKING, text[:60])
        try:
            self._say(text)
        finally:
            if self.after_speaking:
                self.after_speaking()

    def _toggle_mute(self) -> None:
        if self.muted.is_set():
            self.muted.clear()
            log.info("mic on")
        else:
            self.muted.set()
            log.info("mic muted")
        self.set_state(DeskState.IDLE)

    def _next_button(self) -> ButtonEvent | None:
        try:
            return self.buttons.get_nowait()
        except queue.Empty:
            return None

    # ── loop ──────────────────────────────────────────────────────

    async def run_forever(self) -> None:
        while self.running:
            try:
                await self.step()
            except Exception:
                log.exception("desk loop error")
                self.set_state(DeskState.ERROR)
                time.sleep(2)

    async def step(self) -> None:
        """One interaction: wait for a trigger, then handle one ask."""
        self.set_state(DeskState.IDLE)
        if not self.wait_for_trigger():
            return
        text = self.listen()
        if text is None:
            return
        if not text:
            self.say(DIDNT_CATCH)
            return
        reply = await self._handle(text)
        self.say(reply.text)
        while reply.waiting_for_yes:
            reply = await self.confirm()
            if reply is None:
                break
            self.say(reply.text)

    def wait_for_trigger(self) -> bool:
        """Block until the wake word or a short press. Long press toggles mute."""
        while self.running:
            event = self._next_button()
            if event is ButtonEvent.LONG:
                self._toggle_mute()
                continue
            if event is ButtonEvent.SHORT and not self.muted.is_set():
                return True
            if self.muted.is_set():
                # Software mute: the mic is not read at all.
                time.sleep(self.idle_sleep)
                continue
            frame = self.read_frame()
            if not frame:
                self.running = False
                return False
            if self.is_wake(frame):
                return True
        return False

    def listen(self, start_timeout: float = 5.0) -> str | None:
        """Record and transcribe. None means the user pressed or muted mid-way."""
        self.set_state(DeskState.LISTENING)
        pcm = capture_utterance(
            self.read_frame,
            start_timeout_seconds=start_timeout,
            should_stop=lambda: self.muted.is_set() or not self.buttons.empty(),
        )
        if not pcm:
            if self.muted.is_set() or not self.buttons.empty():
                return None
            return ""
        self.set_state(DeskState.THINKING)
        return (self.transcribe(pcm) or "").strip()

    async def confirm(self) -> DeskReply | None:
        """The one-turn window after a preview. Button = yes. Voice is heard without the wake word."""
        deadline = self.clock() + self.confirm_window
        while self.clock() < deadline:
            self.set_state(DeskState.WAITING_YES)
            event = self._next_button()
            if event is ButtonEvent.SHORT:
                self.set_state(DeskState.THINKING)
                return await self.agent.handle("", button=True)
            if event is ButtonEvent.LONG:
                self._toggle_mute()
                self.agent.cancel_pending("was cancelled by muting")
                return DeskReply(CANCELLED, stop="cancelled")
            remaining = max(0.5, deadline - self.clock())
            text = self.listen(start_timeout=remaining)
            if text is None:
                continue  # a button press arrived. Loop picks it up.
            if text:
                return await self._handle(text)
        self.agent.cancel_pending("timed out")
        return DeskReply(CANCELLED, stop="timeout")

    async def _handle(self, text: str) -> DeskReply:
        self.set_state(DeskState.THINKING)
        try:
            return await self.agent.handle(text)
        except Exception as e:
            log.warning("ask failed: %s", type(e).__name__)
            self.agent.pending = None
            return DeskReply(BROKEN, stop="error")
