"""Send Monika's agent spans to Sentry Agent Tracing.

Monika already records her own spans (monika.core.tracing.Tracer). SentryTracer
mirrors each one as a Sentry span that follows Sentry's gen_ai conventions:

    ask:<agent>       -> gen_ai.invoke_agent   "invoke_agent monika_desk"
    llm:<agent>       -> gen_ai.chat           "chat qwen3.5:9b"
    tool:<name>       -> gen_ai.execute_tool   "execute_tool calendar_today"
    preview:<name>    -> gen_ai.execute_tool   "execute_tool add_task" (monika.write_preview)
    write:<name>      -> gen_ai.execute_tool   the approved write, after Seth says yes
    handoff:<a>-><b>  -> gen_ai.handoff

Token usage, finish reasons and tool errors go on the spans. Prompts, tool
arguments and tool results stay on the device unless you turn on
record_content (MONIKA_SENTRY_CONTENT=1), because they hold calendar titles
and email subjects.

Needs `pip install sentry-sdk` (3.x) and SENTRY_DSN.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from monika.core.tracing import Span, SpanKind, Tracer

log = logging.getLogger(__name__)

_OPS = {
    SpanKind.PIPELINE_RUN: ("gen_ai.invoke_agent", "invoke_agent"),
    SpanKind.LLM_CALL: ("gen_ai.chat", "chat"),
    SpanKind.TOOL_CALL: ("gen_ai.execute_tool", "execute_tool"),
    SpanKind.AGENT_HANDOFF: ("gen_ai.handoff", "handoff"),
}


def tool_name_of(span: Span) -> str:
    name = span.metadata.get("function")
    if name:
        return str(name)
    return span.name.split(":", 1)[-1]


def sentry_name(span: Span) -> str:
    if span.kind == SpanKind.PIPELINE_RUN:
        return f"invoke_agent {span.agent_name}"
    if span.kind == SpanKind.LLM_CALL:
        return f"chat {span.model}"
    if span.kind == SpanKind.TOOL_CALL:
        return f"execute_tool {tool_name_of(span)}"
    target = span.metadata.get("target_agent", "")
    return f"handoff from {span.agent_name} to {target}"


def start_attributes(span: Span, provider: str) -> dict[str, Any]:
    """Attributes known when the span starts (Sentry wants these up front)."""
    op, operation = _OPS[span.kind]
    attrs: dict[str, Any] = {
        "sentry.op": op,
        "gen_ai.operation.name": operation,
        "gen_ai.agent.name": span.agent_name or "monika",
    }
    if span.kind in (SpanKind.LLM_CALL, SpanKind.PIPELINE_RUN):
        attrs["gen_ai.provider.name"] = span.metadata.get("provider", provider)
        attrs["gen_ai.request.model"] = span.model
    if span.kind == SpanKind.TOOL_CALL:
        attrs["gen_ai.tool.name"] = tool_name_of(span)
        attrs["gen_ai.tool.type"] = "function"
        attrs["monika.write_preview"] = bool(span.metadata.get("write_preview", False))
        attrs["monika.write_approved"] = bool(span.metadata.get("approved", False))
    if span.kind == SpanKind.AGENT_HANDOFF:
        attrs["monika.handoff.target"] = str(span.metadata.get("target_agent", ""))
    return attrs


def end_attributes(span: Span, record_content: bool) -> dict[str, Any]:
    """Attributes known when the span ends: usage, finish reason, errors."""
    attrs: dict[str, Any] = {}
    meta = span.metadata
    if span.kind == SpanKind.LLM_CALL:
        attrs["gen_ai.usage.input_tokens"] = span.input_tokens
        attrs["gen_ai.usage.output_tokens"] = span.output_tokens
        attrs["gen_ai.usage.total_tokens"] = span.total_tokens
    if span.kind == SpanKind.PIPELINE_RUN:
        tin, tout = int(meta.get("input_tokens", 0)), int(meta.get("output_tokens", 0))
        attrs["gen_ai.usage.input_tokens"] = tin
        attrs["gen_ai.usage.output_tokens"] = tout
        attrs["gen_ai.usage.total_tokens"] = tin + tout
        if meta.get("cache_read_input_tokens"):
            attrs["gen_ai.usage.cache_read.input_tokens"] = int(meta["cache_read_input_tokens"])
    if span.kind == SpanKind.LLM_CALL:
        attrs["gen_ai.response.model"] = meta.get("response_model") or span.model
        if meta.get("finish_reason"):
            attrs["gen_ai.response.finish_reasons"] = str(meta["finish_reason"])
    if span.kind == SpanKind.PIPELINE_RUN:
        attrs["monika.ask.stop"] = str(meta.get("stop", ""))
        attrs["monika.ask.tool_calls"] = int(meta.get("tool_calls", 0))
        attrs["monika.ask.pending_write"] = str(meta.get("pending_write", ""))
    if span.kind == SpanKind.TOOL_CALL and record_content:
        if "arguments" in meta:
            attrs["gen_ai.tool.call.arguments"] = str(meta["arguments"])
        if "result" in meta:
            attrs["gen_ai.tool.call.result"] = str(meta["result"])
    if span.error:
        attrs["error.type"] = str(span.error)
    return attrs


class SentryTracer(Tracer):
    """A Tracer that also opens and closes matching Sentry spans.

    Keeps the local span list too, so the terminal summary and JSON export
    still work. If sentry-sdk is missing or not initialised, it behaves like a
    plain Tracer.
    """

    def __init__(self, *, provider: str = "anthropic", record_content: bool = False,
                 enabled: bool = True, sdk: Any = None):
        super().__init__(enabled=enabled)
        self.provider = provider
        self.record_content = record_content
        if sdk is None:
            try:
                import sentry_sdk as sdk
            except ImportError:
                sdk = None
        self._sdk = sdk
        self._open: dict[int, Any] = {}

    def start_span(self, name: str, kind: SpanKind, **kwargs) -> Span:
        span = super().start_span(name, kind, **kwargs)
        if self._sdk is not None and kind in _OPS:
            try:
                self._open[id(span)] = self._sdk.start_span(
                    name=sentry_name(span), attributes=start_attributes(span, self.provider))
            except Exception:  # tracing must never break an ask
                log.debug("sentry start_span failed", exc_info=True)
        return span

    def end_span(self, span: Span):
        super().end_span(span)
        sentry_span = self._open.pop(id(span), None)
        if sentry_span is None:
            return
        try:
            for key, value in end_attributes(span, self.record_content).items():
                sentry_span.set_attribute(key, value)
            if span.error:
                sentry_span.status = "error"
            sentry_span.end()
        except Exception:
            log.debug("sentry end_span failed", exc_info=True)


def init_sentry(dsn: str | None = None, *, environment: str | None = None,
                release: str | None = None, transport: Any = None) -> bool:
    """Start the Sentry SDK for agent tracing. Returns False if there is no DSN.

    Every ask is traced (traces_sample_rate 1.0). The SDK's own AI integrations
    are turned off so each model call shows up once, from SentryTracer.
    """
    dsn = dsn or os.environ.get("SENTRY_DSN", "")
    if not dsn:
        return False
    import sentry_sdk

    options: dict[str, Any] = {
        "dsn": dsn,
        "traces_sample_rate": 1.0,
        "environment": environment or os.environ.get("SENTRY_ENVIRONMENT", "desk"),
        "release": release or os.environ.get("SENTRY_RELEASE", "monika-openclaw@0.1.0"),
        "auto_enabling_integrations": False,
    }
    if transport is not None:
        options["transport"] = transport
    sentry_sdk.init(**options)
    return True


def content_enabled() -> bool:
    return os.environ.get("MONIKA_SENTRY_CONTENT", "") in ("1", "true", "yes")


def flush(timeout: float = 5.0) -> None:
    try:
        import sentry_sdk
    except ImportError:
        return
    sentry_sdk.flush(timeout=timeout)
