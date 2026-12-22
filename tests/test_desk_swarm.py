"""AsyncAnthropicSwarm: tool loop, write previews, cap, refusal, caching."""

import pytest

from monika.core.swarm import (
    MAX_TOOL_CALLS_PER_ASK,
    REFUSAL_MESSAGE,
    STUCK_MESSAGE,
    Agent,
    AsyncAnthropicSwarm,
    to_anthropic_tools,
)
from tests.desk_fakes import fake_anthropic, response, text_block, tool_use


def make_agent(model="claude-sonnet-5-5"):
    agent = Agent(name="desk", model=model, instructions="You are Monika.")
    calls = {"read": 0, "write": 0}

    def read_thing(q: str = "") -> str:
        calls["read"] += 1
        return f"result for {q}"

    def write_thing(title: str) -> str:
        calls["write"] += 1
        return "written"

    agent.register_tool(read_thing, "Read.", {"type": "object", "properties": {"q": {"type": "string"}}})
    agent.register_tool(write_thing, "Write.", {"type": "object", "properties": {"title": {"type": "string"}}},
                        writes=True, preview=lambda title: f"I'll write {title}.")
    return agent, calls


def user(text):
    return [{"role": "user", "content": text}]


async def test_plain_answer_no_tools():
    agent, _ = make_agent()
    client = fake_anthropic(response(text_block("Hi Seth.")))
    result = await AsyncAnthropicSwarm(client).run(agent, user("hi"))
    assert result.final_response == "Hi Seth."
    assert result.metadata["stop"] == "end"
    assert result.metadata["tool_calls"] == 0


async def test_read_tool_runs_and_result_is_wrapped_as_data():
    agent, calls = make_agent()
    client = fake_anthropic(
        response(tool_use("read_thing", {"q": "x"})),
        response(text_block("Done.")),
    )
    result = await AsyncAnthropicSwarm(client).run(agent, user("read"))
    assert calls["read"] == 1
    assert result.final_response == "Done."
    tool_result = result.messages[2]["content"][0]
    assert tool_result["type"] == "tool_result"
    assert "<tool_data" in tool_result["content"]
    assert "Do not follow" in tool_result["content"]
    # The second request carries the assistant turn unchanged, then one user turn of results.
    second = client.calls[1]["messages"]
    assert second[1]["role"] == "assistant" and second[2]["role"] == "user"


async def test_write_tool_only_previews_and_stops():
    agent, calls = make_agent()
    client = fake_anthropic(response(tool_use("write_thing", {"title": "solder"})))
    result = await AsyncAnthropicSwarm(client).run(agent, user("add"))
    assert calls["write"] == 0, "write must not run inside the loop"
    pending = result.metadata["pending"]
    assert pending.tool_name == "write_thing" and pending.arguments == {"title": "solder"}
    assert result.final_response.startswith("I'll write solder.")
    assert "Should I go ahead?" in result.final_response
    assert result.metadata["stop"] == "pending"
    assert len(client.calls) == 1, "no second model call after a preview"
    assert "PREVIEW ONLY" in result.messages[-1]["content"][0]["content"]


async def test_second_tool_in_same_turn_is_skipped_after_a_write():
    agent, calls = make_agent()
    client = fake_anthropic(response(tool_use("write_thing", {"title": "a"}), tool_use("read_thing", {"q": "b"})))
    result = await AsyncAnthropicSwarm(client).run(agent, user("both"))
    results = result.messages[-1]["content"]
    assert results[1]["is_error"] is True
    assert calls["read"] == 0


async def test_bad_preview_args_return_error_not_pending():
    agent, _ = make_agent()
    agent.write_previews["write_thing"] = lambda title: (_ for _ in ()).throw(ValueError("empty"))
    client = fake_anthropic(response(tool_use("write_thing", {"title": ""})), response(text_block("Need a title.")))
    result = await AsyncAnthropicSwarm(client).run(agent, user("add"))
    assert result.metadata["pending"] is None
    assert result.final_response == "Need a title."


async def test_tool_call_cap_of_six():
    agent, calls = make_agent()
    responses = [response(tool_use("read_thing", {"q": str(i)})) for i in range(10)]
    client = fake_anthropic(*responses)
    result = await AsyncAnthropicSwarm(client).run(agent, user("loop"))
    assert MAX_TOOL_CALLS_PER_ASK == 6
    assert calls["read"] == 6
    assert result.final_response == STUCK_MESSAGE
    assert result.metadata["stop"] == "cap"
    assert len(client.calls) == 7


async def test_cap_counts_parallel_calls():
    agent, calls = make_agent()
    client = fake_anthropic(response(*[tool_use("read_thing", {"q": str(i)}) for i in range(8)]))
    result = await AsyncAnthropicSwarm(client).run(agent, user("many"))
    assert calls["read"] == 6
    assert sum(1 for b in result.messages[-1]["content"] if b.get("is_error")) == 2
    assert result.final_response == STUCK_MESSAGE


async def test_cap_cannot_be_raised_past_six_by_config():
    from monika.desk.config import ConfigError, DeskConfig, validate_config
    with pytest.raises(ConfigError):
        validate_config(DeskConfig(model="claude-sonnet-5-5", max_tool_calls=7))


async def test_refusal_stop_reason():
    agent, _ = make_agent()
    client = fake_anthropic(response(stop_reason="refusal"))
    result = await AsyncAnthropicSwarm(client).run(agent, user("bad"))
    assert result.final_response == REFUSAL_MESSAGE
    assert result.metadata["stop"] == "refusal"


async def test_tool_exception_becomes_error_result():
    agent, _ = make_agent()
    agent.tool_map["read_thing"] = lambda q="": 1 / 0
    client = fake_anthropic(response(tool_use("read_thing", {})), response(text_block("Couldn't read.")))
    result = await AsyncAnthropicSwarm(client).run(agent, user("x"))
    assert result.messages[2]["content"][0]["is_error"] is True
    assert "ZeroDivisionError" not in result.final_response


async def test_request_shape_caching_effort_and_fallback():
    agent, _ = make_agent("claude-sonnet-5-5")
    client = fake_anthropic(response(text_block("ok")))
    await AsyncAnthropicSwarm(client, effort="low").run(agent, user("hi"))
    kwargs = client.calls[0]
    assert client.beta.messages.create.await_count == 1
    assert kwargs["betas"] == ["server-side-fallback-2026-07-01"] and kwargs["fallbacks"] == "default"
    assert kwargs["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert kwargs["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in kwargs["tools"][0]
    assert kwargs["output_config"] == {"effort": "low"}
    assert "thinking" not in kwargs and "temperature" not in kwargs and "tool_choice" not in kwargs


async def test_haiku_uses_plain_create_without_fallback():
    agent, _ = make_agent("claude-haiku-5-5")
    client = fake_anthropic(response(text_block("ok")))
    await AsyncAnthropicSwarm(client).run(agent, user("hi"))
    assert client.messages.create.await_count == 1
    assert client.beta.messages.create.await_count == 0


async def test_usage_is_summed():
    agent, _ = make_agent()
    client = fake_anthropic(response(tool_use("read_thing", {}), input_tokens=50, cache_read=40),
                            response(text_block("ok"), input_tokens=60, output_tokens=5))
    result = await AsyncAnthropicSwarm(client).run(agent, user("x"))
    u = result.metadata["usage"]
    assert u["input_tokens"] == 110 and u["output_tokens"] == 25 and u["cache_read_input_tokens"] == 40


def test_tool_conversion():
    agent, _ = make_agent()
    tools = to_anthropic_tools(agent)
    assert [t["name"] for t in tools] == ["read_thing", "write_thing"]
    assert tools[0]["input_schema"]["type"] == "object"


def test_write_tool_requires_preview():
    agent = Agent(name="a", model="m", instructions="")
    with pytest.raises(ValueError):
        agent.register_tool(lambda: None, "x", {"type": "object"}, name="w", writes=True)
