"""DeskAgent: one conversation with the confirm step for write tools.

Flow for a write:
1. Seth asks ("add a task to buy solder").
2. The model calls add_task. The swarm runs only its preview and stops.
3. Monika says the preview and asks "Should I go ahead?".
4. On the very next turn, a button press or a spoken yes runs the stored
   arguments exactly as previewed. A no cancels. Anything else cancels and is
   handled as a new ask. Nothing carries over past that one turn.
"""

from __future__ import annotations

import datetime as dt
import inspect
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Callable
from zoneinfo import ZoneInfo

from monika.core.swarm import Agent, AsyncAnthropicSwarm, PendingAction
from monika.core.tracing import SpanKind

log = logging.getLogger(__name__)

_YES = re.compile(
    r"^(yes|yeah|yep|yup|sure|ok|okay|do it|go ahead|confirm|please do|go for it|"
    r"yes please|yeah do it|yes do it|sounds good)( please| monika| thanks)?$")
_NO = re.compile(r"^(no|nope|nah|cancel|stop|don't|do not|never ?mind|wait|hold on)\b")
_NEGATION = re.compile(r"\b(no|not|don't|dont|never|wait|cancel|stop)\b")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z' ]+", " ", (text or "").lower()).strip()


def is_yes(text: str) -> bool:
    t = " ".join(_norm(text).split())
    return bool(t) and len(t.split()) <= 5 and bool(_YES.match(t)) and not _NEGATION.search(t)


def is_no(text: str) -> bool:
    return bool(_NO.match(" ".join(_norm(text).split())))


@dataclass
class DeskReply:
    text: str
    waiting_for_yes: bool = False
    stop: str = "end"
    usage: dict | None = None


class DeskAgent:
    def __init__(
        self,
        swarm: AsyncAnthropicSwarm,
        agent: Agent,
        timezone: str = "America/Toronto",
        idle_seconds: int = 300,
        now: Callable[[], dt.datetime] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.swarm = swarm
        self.agent = agent
        self.tz = ZoneInfo(timezone)
        self._now = now or (lambda: dt.datetime.now(self.tz))
        self._clock = clock
        self.idle_seconds = idle_seconds
        self.history: list[dict] = []
        self.pending: PendingAction | None = None
        self._notes: list[str] = []
        self._last = clock()

    # ── public ────────────────────────────────────────────────────

    async def handle(self, text: str = "", *, button: bool = False) -> DeskReply:
        """Handle one turn. button=True means a short button press."""
        self._expire_if_idle()
        self._last = self._clock()
        text = (text or "").strip()

        if self.pending is not None:
            action, self.pending = self.pending, None
            if button or is_yes(text):
                return await self._run_write(action)
            self._notes.append(f"Seth did not approve the {action.tool_name} preview, so nothing was saved.")
            if not text or is_no(text):
                return DeskReply("Okay, I didn't do it.", stop="cancelled")
            # Anything else: drop the pending change and treat it as a new ask.

        if not text:
            return DeskReply("", stop="ignored")
        return await self._ask(text)

    def cancel_pending(self, reason: str = "timed out") -> bool:
        """Drop a waiting change (confirm window ran out). Returns True if one was waiting."""
        if self.pending is None:
            return False
        self._notes.append(f"The {self.pending.tool_name} preview {reason}, so nothing was saved.")
        self.pending = None
        return True

    def reset(self) -> None:
        self.history.clear()
        self.pending = None
        self._notes.clear()

    # ── internals ─────────────────────────────────────────────────

    def _expire_if_idle(self) -> None:
        if self._clock() - self._last > self.idle_seconds:
            self.reset()

    async def _ask(self, text: str) -> DeskReply:
        now = self._now().astimezone(self.tz)
        header = f"[Now: {now.strftime('%A %B')} {now.day}, {now.strftime('%Y')} " \
                 f"{now.hour % 12 or 12}:{now.minute:02d} {'AM' if now.hour < 12 else 'PM'} {now.tzname()}]"
        parts = [f"[Note: {n}]" for n in self._notes] + [header, text]
        self._notes.clear()
        messages = append_user(list(self.history), "\n".join(parts))

        result = await self.swarm.run(self.agent, messages)
        meta = result.metadata
        log.info("ask done: stop=%s tool_calls=%s usage=%s", meta["stop"], meta["tool_calls"], meta["usage"])

        if meta["stop"] == "refusal":
            self.history = []  # do not carry a refused turn forward
        else:
            self.history = result.messages
        self.pending = meta.get("pending")
        return DeskReply(
            text=result.final_response or "Sorry, I lost my words there. Can you ask again?",
            waiting_for_yes=self.pending is not None,
            stop=meta["stop"],
            usage=meta["usage"],
        )

    async def _run_write(self, action: PendingAction) -> DeskReply:
        func = self.agent.tool_map[action.tool_name]
        # The yes turn is its own ask in the trace: no model call, just the approved write.
        tracer = getattr(self.swarm, "tracer", None)
        ask = span = None
        if tracer is not None:
            ask = tracer.start_span(f"ask:{self.agent.name}", SpanKind.PIPELINE_RUN,
                                    agent_name=self.agent.name, model=self.agent.model,
                                    metadata={"provider": getattr(self.swarm, "provider", "anthropic")})
            span = tracer.start_span(f"write:{action.tool_name}", SpanKind.TOOL_CALL,
                                     agent_name=self.agent.name,
                                     metadata={"function": action.tool_name, "approved": True})
        try:
            out = func(**action.arguments)
            if inspect.isawaitable(out):
                out = await out
            text = str(out)
            self._notes.append(f"Seth said yes and {action.tool_name} ran. Result: {text}")
            reply = DeskReply(text, stop="confirmed")
        except Exception as e:
            log.warning("write %s failed: %s", action.tool_name, type(e).__name__)
            self._notes.append(f"Seth said yes but {action.tool_name} failed: {type(e).__name__}.")
            if span is not None:
                span.error = type(e).__name__
            reply = DeskReply("That didn't work. Nothing was saved.", stop="write_failed")
        if tracer is not None:
            tracer.end_span(span)
            ask.metadata.update({"stop": reply.stop, "tool_calls": 1})
            tracer.end_span(ask)
        return reply


def append_user(history: list[dict], text: str) -> list[dict]:
    """Add a user turn, merging into a trailing user message (tool results).

    After a preview or the tool cap, history ends with a user message of
    tool_result blocks. The API needs roles to alternate, so the next ask is
    added to that same message as a text block.
    """
    if history and history[-1]["role"] == "user":
        last = history[-1]
        content = last["content"]
        blocks: list[Any] = list(content) if isinstance(content, list) else [{"type": "text", "text": content}]
        blocks.append({"type": "text", "text": text})
        history[-1] = {**last, "content": blocks}
    else:
        history.append({"role": "user", "content": text})
    return history
