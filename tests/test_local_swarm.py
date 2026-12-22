"""AsyncLocalDeskSwarm: the desk loop on a local OpenAI-compatible model."""

import json

from monika.core.local_swarm import AsyncLocalDeskSwarm
from monika.core.swarm import STUCK_MESSAGE, Agent
from monika.core.tracing import SpanKind, Tracer
from monika.desk.agent import DeskAgent
from monika.desk.trace_run import ScriptedClient, _call, _reply


def make_agent():
    agent = Agent(name="desk", model="qwen3.5:9b", instructions="You are Monika.")
    calls = {"read": 0, "write": 0}

    def read_thing(q: str = "") -> str:
        calls["read"] += 1
        return f"result for {q}"

    def write_thing(title: str) -> str:
        calls["write"] += 1
        return f"wrote {title}"

    def broken() -> str:
        raise RuntimeError("calendar down")

    agent.register_tool(read_thing, "Read.", {"type": "object", "properties": {"q": {"type": "string"}}})
    agent.register_tool(broken, "Breaks.", {"type": "object", "properties": {}})
    agent.register_tool(write_thing, "Write.", {"type": "object", "properties": {"title": {"type": "string"}}},
                        writes=True, preview=lambda title: f"I'll write {title}.")
    return agent, calls


def user(text):
    return [{"role": "user", "content": text}]


async def test_plain_answer():
    agent, _ = make_agent()
    client = ScriptedClient([_reply("Hi Seth.", tokens=(10, 3))])
    result = await AsyncLocalDeskSwarm(client).run(agent, user("hi"))
    assert result.final_response == "Hi Seth."
    assert result.metadata["stop"] == "end"
    assert result.metadata["usage"]["input_tokens"] == 10
    sent = client.requests[0]
    assert sent["messages"][0] == {"role": "system", "content": "You are Monika."}
    assert [t["function"]["name"] for t in sent["tools"]] == ["read_thing", "broken", "write_thing"]


async def test_read_runs_and_result_is_marked_as_data():
    agent, calls = make_agent()
    client = ScriptedClient([_reply(calls=[_call("read_thing", {"q": "x"}, 1)]), _reply("Done.")])
    result = await AsyncLocalDeskSwarm(client).run(agent, user("read"))
    assert calls["read"] == 1
    assert result.final_response == "Done."
    assistant, tool = result.messages[1], result.messages[2]
    assert assistant["tool_calls"][0]["function"]["name"] == "read_thing"
    assert tool["role"] == "tool" and tool["tool_call_id"] == "call_1"
    assert "<tool_data" in tool["content"] and "result for x" in tool["content"]


async def test_write_only_previews_and_stops():
    agent, calls = make_agent()
    client = ScriptedClient([_reply(calls=[_call("write_thing", {"title": "t"}, 1),
                                           _call("read_thing", {}, 2)])])
    result = await AsyncLocalDeskSwarm(client).run(agent, user("write"))
    assert calls == {"read": 0, "write": 0}
    assert result.metadata["stop"] == "pending"
    assert result.metadata["pending"].arguments == {"title": "t"}
    assert "Should I go ahead?" in result.final_response
    assert "Not run" in result.messages[-1]["content"]
    assert len(client.requests) == 1


async def test_tool_error_and_bad_json_go_back_to_the_model():
    agent, _ = make_agent()
    bad = _reply(calls=[_call("broken", {}, 1)])
    bad.choices[0].message.tool_calls.append(
        type(bad.choices[0].message.tool_calls[0])(
            id="call_2", type="function",
            function=type(bad.choices[0].message.tool_calls[0].function)(
                name="read_thing", arguments="{not json")))
    tracer = Tracer()
    client = ScriptedClient([bad, _reply("Sorry, the calendar is down.")])
    result = await AsyncLocalDeskSwarm(client, tracer=tracer).run(agent, user("cal"))
    tool_msgs = [m for m in result.messages if m["role"] == "tool"]
    assert tool_msgs[0]["content"] == "Error: calendar down"
    assert "not valid JSON" in tool_msgs[1]["content"]
    errors = [s.error for s in tracer.spans if s.kind == SpanKind.TOOL_CALL]
    assert errors == ["RuntimeError", "BadToolArguments"]


async def test_tool_cap():
    agent, calls = make_agent()
    many = [_reply(calls=[_call("read_thing", {"q": str(i)}, i)]) for i in range(3)]
    result = await AsyncLocalDeskSwarm(ScriptedClient(many), max_tool_calls=2).run(agent, user("x"))
    assert calls["read"] == 2
    assert result.metadata["stop"] == "cap"
    assert result.final_response == STUCK_MESSAGE


async def test_spans_nest_under_one_ask_with_totals():
    agent, _ = make_agent()
    tracer = Tracer()
    client = ScriptedClient([_reply(calls=[_call("read_thing", {}, 1)], tokens=(100, 5)),
                             _reply("ok", tokens=(120, 2))])
    await AsyncLocalDeskSwarm(client, tracer=tracer).run(agent, user("x"))
    kinds = [s.kind for s in tracer.spans]
    assert kinds == [SpanKind.LLM_CALL, SpanKind.TOOL_CALL, SpanKind.LLM_CALL, SpanKind.PIPELINE_RUN]
    ask = tracer.spans[-1]
    assert ask.metadata["input_tokens"] == 220 and ask.metadata["output_tokens"] == 7
    assert ask.metadata["stop"] == "end" and ask.metadata["tool_calls"] == 1
    assert tracer.summary()["total_tokens"] == 227  # not counted twice


async def test_content_stays_off_unless_asked():
    agent, _ = make_agent()
    for record, expect in ((False, False), (True, True)):
        tracer = Tracer()
        tracer.record_content = record
        client = ScriptedClient([_reply(calls=[_call("read_thing", {"q": "secret"}, 1)]), _reply("ok")])
        await AsyncLocalDeskSwarm(client, tracer=tracer).run(agent, user("x"))
        tool = next(s for s in tracer.spans if s.kind == SpanKind.TOOL_CALL)
        assert ("arguments" in tool.metadata) is expect
        assert ("result" in tool.metadata) is expect


async def test_desk_agent_confirm_flow_on_local_model():
    agent, calls = make_agent()
    tracer = Tracer()
    client = ScriptedClient([_reply(calls=[_call("write_thing", {"title": "solder"}, 1)])])
    desk = DeskAgent(AsyncLocalDeskSwarm(client, tracer=tracer), agent)
    first = await desk.handle("add solder")
    assert first.waiting_for_yes and calls["write"] == 0
    second = await desk.handle("yes")
    assert second.stop == "confirmed" and calls["write"] == 1
    write, ask = tracer.spans[-2], tracer.spans[-1]
    assert write.name == "write:write_thing" and write.metadata["approved"] is True
    assert ask.kind == SpanKind.PIPELINE_RUN and ask.metadata["stop"] == "confirmed"
    # The next ask continues the OpenAI-format history: the tool message stays.
    assert json.dumps(desk.history).count('"role": "tool"') == 1
