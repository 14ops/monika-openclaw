"""Voice loop with fake mic, wake word, STT and speaker."""

from array import array

from monika.desk.agent import DeskReply
from monika.desk.audio import FRAME_BYTES
from monika.desk.hardware import ButtonEvent, DeskState
from monika.desk.runner import CANCELLED, DIDNT_CATCH, DeskRunner

WAKE = b"W" * FRAME_BYTES
LOUD = array("h", [3000] * (FRAME_BYTES // 2)).tobytes()
QUIET = bytes(FRAME_BYTES)


class FakeDesk:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.pending = None
        self.cancelled = []

    async def handle(self, text="", *, button=False):
        self.calls.append((text, button))
        return self.replies.pop(0)

    def cancel_pending(self, reason="timed out"):
        self.cancelled.append(reason)
        return True


class FakeOLED:
    def __init__(self):
        self.states = []

    def show(self, state, line=""):
        self.states.append(state)


def utterance():
    return [LOUD] * 3 + [QUIET] * 20


def make(desk, frames, heard, clock=None):
    it = iter(frames)
    spoken = []
    oled = FakeOLED()
    runner = DeskRunner(
        desk, read_frame=lambda: next(it, b""), is_wake=lambda f: f == WAKE,
        transcribe=lambda pcm: heard.pop(0), say=spoken.append, oled=oled,
        confirm_window_seconds=20, idle_sleep=0, **({"clock": clock} if clock else {}),
    )
    return runner, spoken, oled


async def test_wake_listen_answer():
    desk = FakeDesk([DeskReply("You have photo club at 3:30.")])
    runner, spoken, oled = make(desk, [QUIET, WAKE] + utterance(), ["what's on today"])
    await runner.step()
    assert desk.calls == [("what's on today", False)]
    assert spoken == ["You have photo club at 3:30."]
    assert [DeskState.IDLE, DeskState.LISTENING, DeskState.THINKING, DeskState.SPEAKING] == \
        [s for i, s in enumerate(oled.states) if i == 0 or s != oled.states[i - 1]][:4]


async def test_nothing_heard():
    desk = FakeDesk([])
    runner, spoken, _ = make(desk, [WAKE] + utterance(), [""])
    await runner.step()
    assert spoken == [DIDNT_CATCH] and desk.calls == []


async def test_button_short_press_starts_listening():
    desk = FakeDesk([DeskReply("ok")])
    runner, spoken, _ = make(desk, utterance(), ["hi"])
    runner.press(ButtonEvent.SHORT)
    await runner.step()
    assert desk.calls == [("hi", False)]


async def test_long_press_mutes_and_wake_word_is_ignored():
    desk = FakeDesk([])
    frames = [WAKE] * 5
    runner, _, oled = make(desk, frames, [])
    runner.press(ButtonEvent.LONG)
    runner.press(ButtonEvent.SHORT)  # ignored while muted

    calls = {"n": 0}
    real_next = runner._next_button

    def next_button():
        calls["n"] += 1
        if calls["n"] > 5:
            runner.running = False
        return real_next()

    runner._next_button = next_button
    await runner.step()
    assert runner.muted.is_set()
    assert DeskState.MUTED in oled.states
    assert desk.calls == []


async def test_confirm_by_button():
    desk = FakeDesk([DeskReply("I'll add buy solder. Should I go ahead?", waiting_for_yes=True),
                     DeskReply('Added the task "buy solder".')])
    runner, spoken, oled = make(desk, [WAKE] + utterance(), ["add buy solder"])
    real_listen = runner.listen

    def listen(start_timeout=5.0):
        if runner.state is DeskState.WAITING_YES:
            runner.press(ButtonEvent.SHORT)
            return None
        return real_listen(start_timeout)

    runner.listen = listen
    await runner.step()
    assert desk.calls[-1] == ("", True)
    assert spoken[-1] == 'Added the task "buy solder".'
    assert DeskState.WAITING_YES in oled.states


async def test_confirm_by_voice_without_wake_word():
    desk = FakeDesk([DeskReply("Preview. Should I go ahead?", waiting_for_yes=True), DeskReply("Saved.")])
    runner, spoken, _ = make(desk, [WAKE] + utterance() + utterance(), ["add x", "yes"])
    await runner.step()
    assert desk.calls == [("add x", False), ("yes", False)]
    assert spoken[-1] == "Saved."


async def test_confirm_times_out_and_cancels():
    t = [0.0]

    def clock():
        t[0] += 6
        return t[0]

    desk = FakeDesk([DeskReply("Preview. Should I go ahead?", waiting_for_yes=True)])
    runner, spoken, _ = make(desk, [WAKE] + utterance() + [QUIET] * 400, ["add x"], clock=clock)
    await runner.step()
    assert desk.cancelled == ["timed out"]
    assert spoken[-1] == CANCELLED
