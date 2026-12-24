"""Desk tool loop on a local model (Ollama or any OpenAI-compatible server).

Same rules as AsyncAnthropicSwarm, so DeskAgent works unchanged:
- Read tools run freely. Write tools only run their preview, record a
  PendingAction and stop the ask until Seth says yes.
- At most max_tool_calls tool calls per ask.
- metadata keys: pending, tool_calls, usage, stop.

Messages use the OpenAI chat format (assistant turns with tool_calls, then
one "tool" message per call), so pass the history back exactly as returned.
"""

from __future__ import annotations

import inspect
import json
from collections.abc import Callable
from typing import Any

from monika.core.swarm import (
    MAX_TOOL_CALLS_PER_ASK,
    STUCK_MESSAGE,
    Agent,
    AsyncMonikaSwarm,
    PendingAction,
    SwarmResult,
    _clip,
    _wrap_tool_result,
    finish_ask_span,
)
from monika.core.tracing import SpanKind, Tracer

DEFAULT_OLLAMA_URL = "http://localhost:11434/v1"


class AsyncLocalDeskSwarm:
    """Manual tool loop over the OpenAI chat completions API."""

    provider = "ollama"

    def __init__(
        self,
        client: Any = None,
        *,
        base_url: str = DEFAULT_OLLAMA_URL,
        tracer: Tracer | None = None,
        max_tokens: int = 2000,
        max_tool_calls: int = MAX_TOOL_CALLS_PER_ASK,
        result_wrapper: Callable[[str, str], str] | None = None,
        provider: str | None = None,
    ):
        if client is None:
            from openai import AsyncOpenAI  # lazy: tests pass a fake

            client = AsyncOpenAI(base_url=base_url, api_key="local")
        self.client = client
        self.tracer = tracer or Tracer(enabled=False)
        self.max_tokens = max_tokens
        self.max_tool_calls = max_tool_calls
        self.result_wrapper = result_wrapper or _wrap_tool_result
        self.shared_context: dict[str, Any] = {}
        if provider:
            self.provider = provider

    async def run(self, agent: Agent, messages: list[dict]) -> SwarmResult:
        span = self.tracer.start_span(f"ask:{agent.name}", SpanKind.PIPELINE_RUN,
                                      agent_name=agent.name, model=agent.model,
                                      metadata={"provider": self.provider})
        try:
            result = await self._run(agent, messages)
        except Exception as e:
            span.error = type(e).__name__
            self.tracer.end_span(span)
            raise
        finish_ask_span(span, result)
        self.tracer.end_span(span)
        return result

    async def _run(self, agent: Agent, messages: list[dict]) -> SwarmResult:
        history = list(messages)
        usage = {"input_tokens": 0, "output_tokens": 0,
                 "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}
        tool_calls = 0

        for _ in range(self.max_tool_calls + 1):
            response = await self._call_llm(agent, history, usage)
            choice = response.choices[0]
            message = choice.message
            calls = list(message.tool_calls or [])
            if not calls:
                text = (message.content or "").strip()
                history.append({"role": "assistant", "content": text})
                stop = "max_tokens" if choice.finish_reason == "length" else "end"
                return _result(agent, history, text, stop, tool_calls, usage)

            history.append({
                "role": "assistant",
                "content": message.content or "",
                "tool_calls": [{"id": c.id, "type": "function",
                                "function": {"name": c.function.name,
                                             "arguments": c.function.arguments or "{}"}}
                               for c in calls],
            })

            pending: PendingAction | None = None
            capped = False
            for call in calls:
                if tool_calls >= self.max_tool_calls:
                    capped = True
                    history.append(_tool_msg(call.id, "Not run: tool call limit reached."))
                    continue
                if pending is not None:
                    history.append(_tool_msg(
                        call.id, "Not run: another change is waiting for the user's yes."))
                    continue
                tool_calls += 1
                name = call.function.name
                args, bad = _parse_args(call.function.arguments)
                if bad:
                    history.append(_tool_msg(call.id, self._bad_args(agent, name, bad)))
                    continue
                if name in agent.write_previews:
                    pending, content = self._preview(agent, name, args)
                    history.append(_tool_msg(call.id, content))
                    continue
                history.append(_tool_msg(call.id, await self._execute_read(agent, name, args)))

            if pending is not None:
                text = f"{pending.preview} Should I go ahead? Say yes or press the button."
                result = _result(agent, history, text, "pending", tool_calls, usage)
                result.metadata["pending"] = pending
                return result
            if capped:
                return _result(agent, history, STUCK_MESSAGE, "cap", tool_calls, usage)

        return _result(agent, history, STUCK_MESSAGE, "cap", tool_calls, usage)

    # ── internals ──────────────────────────────────────────────────

    async def _call_llm(self, agent: Agent, history: list[dict], usage: dict):
        span = self.tracer.start_span(f"llm:{agent.name}", SpanKind.LLM_CALL,
                                      agent_name=agent.name, model=agent.model,
                                      metadata={"provider": self.provider})
        kwargs: dict[str, Any] = {
            "model": agent.model,
            "max_tokens": self.max_tokens,
            "messages": [{"role": "system", "content": agent.instructions}] + history,
        }
        if agent.tools:
            kwargs["tools"] = agent.tools
        try:
            response = await self.client.chat.completions.create(**kwargs)
        except Exception as e:
            span.error = type(e).__name__
            self.tracer.end_span(span)
            raise
        u = getattr(response, "usage", None)
        if u is not None:
            span.input_tokens = int(getattr(u, "prompt_tokens", 0) or 0)
            span.output_tokens = int(getattr(u, "completion_tokens", 0) or 0)
            usage["input_tokens"] += span.input_tokens
            usage["output_tokens"] += span.output_tokens
        span.metadata["finish_reason"] = str(response.choices[0].finish_reason or "")
        span.metadata["response_model"] = str(getattr(response, "model", "") or "")
        self.tracer.end_span(span)
        return response

    def _bad_args(self, agent: Agent, name: str, error: str) -> str:
        span = self.tracer.start_span(f"tool:{name}", SpanKind.TOOL_CALL, agent_name=agent.name,
                                      metadata={"function": name})
        span.error = "BadToolArguments"
        self.tracer.end_span(span)
        return f"Error: the arguments were not valid JSON ({error}). Call the tool again."

    def _preview(self, agent: Agent, name: str, args: dict) -> tuple[PendingAction | None, str]:
        span = self.tracer.start_span(f"preview:{name}", SpanKind.TOOL_CALL, agent_name=agent.name,
                                      metadata={"function": name, "write_preview": True})
        if self.tracer.record_content:
            span.metadata["arguments"] = _clip(json.dumps(args, ensure_ascii=False, default=str))
        try:
            text = agent.write_previews[name](**args)
        except Exception as e:
            span.error = type(e).__name__
            self.tracer.end_span(span)
            return None, f"Error: {e}"
        if self.tracer.record_content:
            span.metadata["result"] = _clip(str(text))
        self.tracer.end_span(span)
        pending = PendingAction(tool_name=name, arguments=args, preview=str(text))
        return pending, (
            "PREVIEW ONLY. Nothing was changed. The user must say yes or press the "
            f"button on their next turn before this runs. Preview: {text}"
        )

    async def _execute_read(self, agent: Agent, name: str, args: dict) -> str:
        span = self.tracer.start_span(f"tool:{name}", SpanKind.TOOL_CALL, agent_name=agent.name,
                                      metadata={"function": name})
        if self.tracer.record_content:
            span.metadata["arguments"] = _clip(json.dumps(args, ensure_ascii=False, default=str))
        func = agent.tool_map.get(name)
        if func is None:
            span.error = "UnknownTool"
            self.tracer.end_span(span)
            return f"Error: unknown tool '{name}'"
        if "context" in inspect.signature(func).parameters:
            args["context"] = self.shared_context
        try:
            result = func(**args)
            if inspect.isawaitable(result):
                result = await result
        except Exception as e:
            span.error = type(e).__name__
            self.tracer.end_span(span)
            return f"Error: {e}"
        text = AsyncMonikaSwarm._format_tool_result(result)
        if self.tracer.record_content:
            span.metadata["result"] = _clip(text)
        self.tracer.end_span(span)
        return self.result_wrapper(name, text)


def _parse_args(raw: str | None) -> tuple[dict, str]:
    try:
        args = json.loads(raw or "{}")
    except ValueError as e:
        return {}, str(e)
    if not isinstance(args, dict):
        return {}, "expected a JSON object"
    return args, ""


def _tool_msg(call_id: str, content: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def _result(agent, history, text, stop, tool_calls, usage) -> SwarmResult:
    return SwarmResult(
        agent=agent, messages=history, final_response=text,
        metadata={"pending": None, "stop": stop, "tool_calls": tool_calls, "usage": dict(usage)},
    )
