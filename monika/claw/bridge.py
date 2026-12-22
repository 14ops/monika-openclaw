"""Shows OpenClaw's proposals on Monika's desk app and runs them only on Seth's Approve.

The bridge polls the queue. When a proposal shows up it:
1. rebuilds the preview itself from the arguments (so the card shows what will run),
2. keeps those arguments in memory,
3. puts the approvals card up and has Monika say it out loud in the chat.

Approve runs the kept arguments. Not now, a timeout, or an edit to the file
after it was shown all leave everything unchanged. One proposal at a time.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

from monika.claw.queue import Proposal, ProposalQueue, SeenStore
from monika.claw.services import ClawTools

log = logging.getLogger(__name__)

LABELS = {"add_task": "OpenClaw: add a task", "draft_reply": "OpenClaw: save a reply draft"}


@dataclass
class Shown:
    proposal: Proposal
    arguments: dict[str, Any]
    preview: str


class ClawBridge:
    def __init__(self, queue: ProposalQueue, make_tools: Callable[[], ClawTools],
                 poll_seconds: float = 1.0, clock: Callable[[], float] = time.time):
        self.queue = queue
        self.make_tools = make_tools
        self.seen = SeenStore(queue.home)
        self.poll_seconds = poll_seconds
        self.clock = clock
        self.current: Shown | None = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.on_change: Callable[[str], None] = lambda event: None

    # ── lifecycle ────────────────────────────────────────────

    def start(self, on_change: Callable[[str], None]) -> None:
        self.on_change = on_change
        self._thread = threading.Thread(target=self._run, name="claw-bridge", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.wait(self.poll_seconds):
            try:
                self.poll()
            except Exception as e:  # keep the app alive
                log.warning("claw poll failed: %s", type(e).__name__)

    # ── queue ────────────────────────────────────────────────

    def _tools(self) -> ClawTools:
        tools = self.make_tools()
        tools.google.seen_messages.update(self.seen.load())
        return tools

    def poll(self) -> str | None:
        """Pick up the next proposal or expire the shown one. Returns an event name."""
        with self._lock:
            if self.current is not None:
                if self.queue.is_expired(self.current.proposal):
                    self.queue.decide(self.current.proposal.id, "expired",
                                      "Nobody approved it in time, so nothing changed.")
                    self.current = None
                    event = "expired"
                else:
                    return None
            else:
                event = None
            for p in self.queue.pending():
                try:
                    preview = self._preview(p)
                except Exception as e:
                    self.queue.decide(p.id, "failed", f"Monika couldn't read it: {e}")
                    continue
                self.current = Shown(p, dict(p.arguments), preview)
                event = "new"
                break
        if event:
            self.on_change(event)
        return event

    def _preview(self, p: Proposal) -> str:
        g = self._tools().google
        a = p.arguments
        if p.tool == "add_task":
            return g.add_task_preview(a.get("title", ""), a.get("notes", ""), a.get("due_date", ""))
        if p.tool == "draft_reply":
            text = g.draft_reply_preview(a.get("message_id", ""), a.get("body", ""))
            meta = g.seen_messages.get(str(a.get("message_id")), {})
            return text + f" (To: {meta.get('from', '?')})"
        raise ValueError(f"{p.tool} is not something Monika does")

    def info(self) -> dict | None:
        shown = self.current
        if shown is None:
            return None
        left = max(0.0, self.queue.ttl - (self.clock() - shown.proposal.created))
        return {
            "tool": shown.proposal.tool,
            "label": LABELS.get(shown.proposal.tool, shown.proposal.tool),
            "preview": shown.preview,
            "seconds_left": left,
            "window": self.queue.ttl,
            "source": "openclaw",
        }

    def approve(self) -> str:
        with self._lock:
            shown, self.current = self.current, None
        if shown is None:
            return ""
        latest = self.queue.get(shown.proposal.id)
        if latest is None or latest.status != "pending":
            return "That one isn't waiting anymore, so I didn't do anything."
        try:
            tools = self._tools()
            func = getattr(tools.google, shown.proposal.tool)
            result = str(func(**shown.arguments))
        except Exception as e:
            log.warning("claw write %s failed: %s", shown.proposal.tool, type(e).__name__)
            self.queue.decide(shown.proposal.id, "failed", type(e).__name__)
            return "That didn't work. Nothing was saved."
        self.queue.decide(shown.proposal.id, "approved", result)
        return result

    def decline(self) -> str:
        with self._lock:
            shown, self.current = self.current, None
        if shown is None:
            return ""
        latest = self.queue.get(shown.proposal.id)
        if latest is not None and latest.status == "pending":
            self.queue.decide(shown.proposal.id, "declined", "Seth said no.")
        return "Okay, I didn't do it. I'll let OpenClaw know."
