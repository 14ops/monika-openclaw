"""SentryTracer: Monika's spans arrive in Sentry with the gen_ai conventions."""

import io
from typing import ClassVar

import pytest

sentry_sdk = pytest.importorskip("sentry_sdk")

from sentry_sdk.transport import Transport

from monika.core import sentry_tracing
from monika.core.tracing import SpanKind
from monika.desk.trace_run import ASKS, build, run_asks


class Capture(Transport):
    spans: ClassVar[list[dict]] = []

    def capture_envelope(self, envelope):
        for item in envelope.items:
            payload = item.payload.json
            if item.headers.get("type") == "span" and payload:
                Capture.spans.extend(payload.get("items", []))


def attrs(span: dict) -> dict:
    return {k: v["value"] for k, v in span.get("attributes", {}).items()}


@pytest.fixture
def captured(tmp_path):
    Capture.spans = []
    assert sentry_tracing.init_sentry("https://key@o0.ingest.sentry.io/1", transport=Capture)
    yield tmp_path
    sentry_sdk.flush()
    sentry_sdk.get_client().close()


async def run_scripted(home, record_content=False):
    tracer = sentry_tracing.SentryTracer(provider="ollama", record_content=record_content)
    desk = build("scripted", "qwen3.5:9b", "", home, tracer)
    await run_asks(desk, ASKS, out=io.StringIO())
    sentry_sdk.flush()
    return tracer


def test_no_dsn_means_no_sentry(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert sentry_tracing.init_sentry() is False


async def test_scripted_run_sends_gen_ai_spans(captured):
    await run_scripted(captured)
    spans = Capture.spans
    ops = [attrs(s)["sentry.op"] for s in spans]
    assert ops.count("gen_ai.invoke_agent") == 6  # five asks reach the model, plus the yes turn
    assert ops.count("gen_ai.chat") == 9
    tools = [attrs(s)["gen_ai.tool.name"] for s in spans if attrs(s)["sentry.op"] == "gen_ai.execute_tool"]
    assert tools == ["calendar_today", "inbox_summary", "add_task", "add_task", "pr_status",
                     "inbox_summary", "draft_reply"]

    chat = next(s for s in spans if attrs(s)["sentry.op"] == "gen_ai.chat")
    a = attrs(chat)
    assert chat["name"] == "chat qwen3.5:9b"
    assert a["gen_ai.provider.name"] == "scripted"  # the swarm says which backend ran
    assert a["gen_ai.request.model"] == "qwen3.5:9b"
    assert a["gen_ai.response.model"] == "scripted"
    assert a["gen_ai.usage.input_tokens"] == 1180 and a["gen_ai.usage.output_tokens"] == 22
    assert a["gen_ai.response.finish_reasons"] == "tool_calls"

    # Every chat and tool span sits under an invoke_agent span in the same trace.
    by_id = {s["span_id"]: s for s in spans}
    for s in spans:
        if attrs(s)["sentry.op"] != "gen_ai.invoke_agent":
            parent = by_id[s["parent_span_id"]]
            assert attrs(parent)["sentry.op"] == "gen_ai.invoke_agent"
            assert parent["trace_id"] == s["trace_id"]


async def test_write_preview_and_approval_are_marked(captured):
    await run_scripted(captured)
    adds = [attrs(s) for s in Capture.spans if attrs(s).get("gen_ai.tool.name") == "add_task"]
    assert [a["monika.write_preview"] for a in adds] == [True, False]
    assert [a["monika.write_approved"] for a in adds] == [False, True]
    asks = [attrs(s) for s in Capture.spans if attrs(s)["sentry.op"] == "gen_ai.invoke_agent"]
    assert [a["monika.ask.stop"] for a in asks] == ["end", "end", "pending", "confirmed", "end",
                                                    "pending"]
    assert asks[2]["monika.ask.pending_write"] == "add_task"
    assert asks[0]["gen_ai.usage.total_tokens"] == 1180 + 22 + 1290 + 31


async def test_content_is_only_sent_when_turned_on(captured):
    await run_scripted(captured)
    tool_attrs = [attrs(s) for s in Capture.spans if attrs(s)["sentry.op"] == "gen_ai.execute_tool"]
    assert not any("gen_ai.tool.call.result" in a for a in tool_attrs)
    Capture.spans = []
    await run_scripted(captured, record_content=True)
    cal = next(attrs(s) for s in Capture.spans if attrs(s).get("gen_ai.tool.name") == "calendar_today")
    assert '"day": "today"' in cal["gen_ai.tool.call.arguments"]
    assert "Photo club holiday shoot" in cal["gen_ai.tool.call.result"]


def test_errors_set_status_and_type(captured):
    tracer = sentry_tracing.SentryTracer(provider="ollama")
    ask = tracer.start_span("ask:monika_desk", SpanKind.PIPELINE_RUN, agent_name="monika_desk",
                            model="m")
    tool = tracer.start_span("tool:calendar_today", SpanKind.TOOL_CALL, agent_name="monika_desk",
                             metadata={"function": "calendar_today"})
    tool.error = "HttpError"
    tracer.end_span(tool)
    tracer.end_span(ask)
    sentry_sdk.flush()
    sent = next(s for s in Capture.spans if s["name"] == "execute_tool calendar_today")
    assert sent["status"] == "error"
    assert attrs(sent)["error.type"] == "HttpError"


def test_tracer_works_without_sentry_sdk():
    tracer = sentry_tracing.SentryTracer(sdk=None)
    tracer._sdk = None
    span = tracer.start_span("llm:x", SpanKind.LLM_CALL, agent_name="x", model="m")
    tracer.end_span(span)
    assert tracer.summary()["total_spans"] == 1
