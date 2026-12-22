"""DeskAgent confirm flow: a write runs only on a yes in the very next turn."""

import datetime as dt
from zoneinfo import ZoneInfo

import pytest

from monika.core.swarm import Agent, AsyncAnthropicSwarm
from monika.desk.agent import DeskAgent, append_user, is_no, is_yes
from tests.desk_fakes import fake_anthropic, response, text_block, tool_use

TZ = ZoneInfo("America/Toronto")


def setup(*responses, clock=None):
    agent = Agent(name="desk", model="claude-sonnet-5-5", instructions="sys")
    writes = []
    agent.register_tool(lambda title: writes.append(title) or f"Added {title}.", "Add a task.",
                        {"type": "object", "properties": {"title": {"type": "string"}}},
                        name="add_task", writes=True, preview=lambda title: f"I'll add {title}.")
    client = fake_anthropic(*responses)
    desk = DeskAgent(AsyncAnthropicSwarm(client), agent,
                     now=lambda: dt.datetime(2026, 12, 18, 15, 5, tzinfo=TZ),
                     **({"clock": clock} if clock else {}))
    return desk, writes, client


@pytest.mark.parametrize("text", ["yes", "Yes.", "yeah do it", "okay", "go ahead", "Sure please", "yes monika"])
def test_is_yes(text):
    assert is_yes(text)


@pytest.mark.parametrize("text", ["", "no", "yes but don't", "not yet", "yes wait",
                                  "yes add three more tasks and email everyone about it", "what"])
def test_not_yes(text):
    assert not is_yes(text)


def test_is_no():
    assert is_no("No thanks") and is_no("cancel that") and is_no("never mind")
    assert not is_no("now what")


async def test_spoken_yes_runs_exact_previewed_args():
    desk, writes, client = setup(response(tool_use("add_task", {"title": "buy solder"})))
    r1 = await desk.handle("add buy solder to my tasks")
    assert r1.waiting_for_yes and r1.text.startswith("I'll add buy solder.")
    assert writes == []
    r2 = await desk.handle("yes")
    assert r2.stop == "confirmed" and r2.text == "Added buy solder."
    assert writes == ["buy solder"]
    assert len(client.calls) == 1, "confirming does not call the model"


async def test_button_press_confirms():
    desk, writes, _ = setup(response(tool_use("add_task", {"title": "x"})))
    await desk.handle("add x")
    r = await desk.handle("", button=True)
    assert r.stop == "confirmed" and writes == ["x"]


async def test_no_cancels():
    desk, writes, _ = setup(response(tool_use("add_task", {"title": "x"})))
    await desk.handle("add x")
    r = await desk.handle("no")
    assert r.text == "Okay, I didn't do it." and writes == []
    assert desk.pending is None


async def test_yes_only_counts_on_the_next_turn():
    desk, writes, _ = setup(
        response(tool_use("add_task", {"title": "x"})),
        response(text_block("It's 3 PM.")),
        response(text_block("Yes to what?")),
    )
    await desk.handle("add x")
    r = await desk.handle("what time is it")  # unrelated: cancels and is a new ask
    assert r.text == "It's 3 PM." and desk.pending is None
    await desk.handle("yes")  # too late, goes to the model as a normal ask
    assert writes == []


async def test_note_about_cancel_reaches_model_and_history_stays_valid():
    desk, _, client = setup(response(tool_use("add_task", {"title": "x"})), response(text_block("ok")))
    await desk.handle("add x")
    await desk.handle("what's on today")
    msgs = client.calls[1]["messages"]
    roles = [m["role"] for m in msgs]
    assert roles == ["user", "assistant", "user"], "the new ask merges into the tool_result turn"
    last = msgs[-1]["content"]
    assert last[0]["type"] == "tool_result"
    assert "did not approve" in last[-1]["text"] and "[Now: Friday December 18, 2026 3:05 PM" in last[-1]["text"]


async def test_timeout_cancel():
    desk, writes, _ = setup(response(tool_use("add_task", {"title": "x"})))
    await desk.handle("add x")
    assert desk.cancel_pending() is True
    r = await desk.handle("", button=True)
    assert r.stop == "ignored" and writes == []


async def test_failed_write_is_reported_plainly():
    desk, _, _ = setup(response(tool_use("add_task", {"title": "x"})))
    desk.agent.tool_map["add_task"] = lambda title: 1 / 0
    await desk.handle("add x")
    r = await desk.handle("yes")
    assert r.stop == "write_failed" and "Nothing was saved" in r.text


async def test_idle_reset_clears_history_and_pending():
    t = [0.0]
    desk, writes, _ = setup(response(tool_use("add_task", {"title": "x"})), response(text_block("hi")),
                            clock=lambda: t[0])
    await desk.handle("add x")
    t[0] = 1000.0
    await desk.handle("yes")  # pending expired with the session
    assert writes == []


async def test_refusal_drops_history():
    desk, _, _ = setup(response(stop_reason="refusal"))
    r = await desk.handle("something bad")
    assert r.stop == "refusal" and desk.history == []


def test_append_user_merges():
    h = [{"role": "user", "content": "a"}, {"role": "assistant", "content": []},
         {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "1", "content": "r"}]}]
    append_user(h, "next")
    assert len(h) == 3 and h[-1]["content"][-1] == {"type": "text", "text": "next"}
    h2 = [{"role": "assistant", "content": []}]
    append_user(h2, "x")
    assert h2[-1] == {"role": "user", "content": "x"}
