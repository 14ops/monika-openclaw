"""Monika's desktop app for a Windows, macOS or Linux PC.

    python -m monika.desk --pc --demo   scripted replies, no keys or sign-in
    python -m monika.desk --pc          the real desk agent

A small local web app: Python serves one page on 127.0.0.1 and opens it in an
app window (Edge or Chrome with --app, else your default browser). No extra
packages are needed for the UI itself.

The page shows Monika's face (the firmware sprites, animated with the LED
ring patterns), a chat history, a status line, a text box, push-to-talk and
an approvals card for anything that waits on your yes. It drives the same
DeskAgent as the Pi, with the same rules: writes only run after a yes, and a
preview is cancelled if nobody answers within the confirm window.

Push-to-talk records in the page, sends 16 kHz PCM here, and transcribes it
with faster-whisper if it is installed. Without it, typing still works.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import shutil
import subprocess
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable

from monika.desk.agent import DeskReply, is_no, is_yes
from monika.desk.faces import FACES
from monika.desk.hardware import STATE_COLORS, DeskState

log = logging.getLogger(__name__)

PAGE_PATH = Path(__file__).with_name("pc_app.html")
MAX_TEXT = 2000
MAX_VOICE_BYTES = 16000 * 2 * 60  # 60 s of 16 kHz 16-bit mono
LONG_POLL_SECONDS = 20.0

# Which face goes with each state. Desk states carry no emotion, so pick one per state.
STATE_FACE = {
    DeskState.IDLE: "neutral",
    DeskState.LISTENING: "curious",
    DeskState.THINKING: "focused",
    DeskState.SPEAKING: "happy",
    DeskState.WAITING_YES: "caring",
    DeskState.MUTED: "neutral",
    DeskState.ERROR: "concerned",
}

STATUS_TEXT = {
    DeskState.IDLE: "Ready",
    DeskState.LISTENING: "Listening",
    DeskState.THINKING: "Thinking",
    DeskState.SPEAKING: "Talking",
    DeskState.WAITING_YES: "Waiting for your yes",
    DeskState.MUTED: "Mic off",
    DeskState.ERROR: "Something broke",
}

TOOL_LABELS = {
    "add_task": "Add a task",
    "draft_reply": "Save a reply draft",
}

BROKEN = "Something went wrong on my end. Try again in a bit."


class Busy(Exception):
    pass


class DeskController:
    """Holds the app state and runs the agent on its own asyncio loop.

    Every public method is safe to call from the HTTP threads.
    """

    def __init__(self, desk, *, stt: Callable[[bytes], str] | None = None,
                 confirm_window_seconds: float = 20.0, model: str = "",
                 clock: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time,
                 claw=None):
        self.desk = desk
        self.stt = stt
        self.confirm_window = confirm_window_seconds
        self.model = model
        self.clock = clock
        self.wall = wall
        self.state = DeskState.IDLE
        self.muted = False
        self.busy = False
        self.messages: list[dict[str, Any]] = []
        self.pending_deadline: float | None = None
        self.version = 0
        self._cond = threading.Condition()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_forever, name="desk-loop", daemon=True)
        self._thread.start()
        self._timer: threading.Timer | None = None
        self._turn_id = 0
        # OpenClaw proposals (monika.claw.bridge.ClawBridge), shown when the desk has none.
        self.claw = claw
        if claw is not None:
            claw.start(self._claw_event)

    # ── state ────────────────────────────────────────────────

    def _bump(self) -> None:
        with self._cond:
            self.version += 1
            self._cond.notify_all()

    def _set(self, state: DeskState) -> None:
        if state is DeskState.IDLE and self.muted:
            state = DeskState.MUTED
        self.state = state
        self._bump()

    def _say(self, role: str, text: str) -> None:
        self.messages.append({"role": role, "text": text, "at": self.wall()})
        self._bump()

    def _pending_info(self) -> dict | None:
        action = getattr(self.desk, "pending", None)
        if action is None:
            return self.claw.info() if self.claw is not None else None
        left = None
        if self.pending_deadline is not None:
            left = max(0.0, self.pending_deadline - self.clock())
        name = getattr(action, "tool_name", "change")
        return {
            "tool": name,
            "label": TOOL_LABELS.get(name, name.replace("_", " ").capitalize()),
            "preview": getattr(action, "preview", ""),
            "seconds_left": left,
            "window": self.confirm_window,
        }

    def snapshot(self) -> dict:
        state = self.state
        return {
            "version": self.version,
            "state": state.value,
            "status": STATUS_TEXT[state],
            "face": STATE_FACE[state],
            "led": list(STATE_COLORS[state]),
            "muted": self.muted,
            "busy": self.busy,
            "messages": self.messages[-200:],
            "pending": self._pending_info(),
            "voice": self.stt is not None,
            "model": self.model,
        }

    def wait(self, since: int, timeout: float = LONG_POLL_SECONDS) -> dict:
        with self._cond:
            self._cond.wait_for(lambda: self.version != since, timeout=timeout)
        return self.snapshot()

    # ── actions ──────────────────────────────────────────────

    def _run(self, coro) -> None:
        if self.busy:
            coro.close()
            raise Busy()
        self.busy = True
        self.state = DeskState.THINKING
        self._bump()
        asyncio.run_coroutine_threadsafe(coro, self._loop)

    async def _turn(self, text: str = "", button: bool = False) -> None:
        if (text and self._claw_waiting() and getattr(self.desk, "pending", None) is None
                and (is_yes(text) or is_no(text))):
            await self._claw_decide(is_yes(text))
            return
        self._turn_id += 1
        turn_id = self._turn_id
        self._cancel_timer()
        self._set(DeskState.THINKING)
        try:
            reply: DeskReply = await self.desk.handle(text, button=button)
        except Exception as e:
            log.warning("ask failed: %s", type(e).__name__)
            self.desk.pending = None
            self._say("monika", BROKEN)
            self.busy = False
            self._set(DeskState.ERROR)
            return
        if reply.text:
            self._say("monika", reply.text)
        self.busy = False
        if reply.waiting_for_yes and getattr(self.desk, "pending", None) is not None:
            self.pending_deadline = self.clock() + self.confirm_window
            self._start_timer()
            self._set(DeskState.WAITING_YES)
        else:
            self.pending_deadline = None
            self._set(DeskState.SPEAKING if reply.text else DeskState.IDLE)
            self._loop.call_later(min(6.0, 1.5 + len(reply.text) / 40), self._settle, turn_id)

    def _settle(self, turn_id: int) -> None:
        if self._turn_id == turn_id and self.state is DeskState.SPEAKING:
            self._set(DeskState.IDLE)

    def ask(self, text: str) -> None:
        text = (text or "").strip()[:MAX_TEXT]
        if not text:
            return
        if self.busy:
            raise Busy()
        self._say("you", text)
        self._run(self._turn(text))

    def approve(self) -> None:
        if getattr(self.desk, "pending", None) is None:
            if self._claw_waiting():
                self._say("you", "Yes, go ahead.")
                self._run(self._claw_decide(True))
            return
        self._say("you", "Yes, go ahead.")
        self._run(self._turn("", button=True))

    def decline(self) -> None:
        if getattr(self.desk, "pending", None) is None:
            if self._claw_waiting():
                self._say("you", "No.")
                self._run(self._claw_decide(False))
            return
        self._say("you", "No.")
        self._run(self._turn("no"))

    # ── OpenClaw proposals ───────────────────────────────────

    def _claw_waiting(self) -> bool:
        return self.claw is not None and self.claw.current is not None

    def _claw_event(self, event: str) -> None:
        """Called from the bridge thread when a proposal shows up or times out."""
        if event == "new":
            info = self.claw.info()
            if info:
                self._say("monika", f"OpenClaw is asking for something. {info['preview']} "
                                    "Should I go ahead?")
            if not self.busy:
                self._set(DeskState.WAITING_YES)
        elif event == "expired":
            self._say("monika", "OpenClaw's request timed out, so I didn't do it.")
            if not self.busy and self._pending_info() is None:
                self._set(DeskState.IDLE)

    async def _claw_decide(self, yes: bool) -> None:
        self._set(DeskState.THINKING)
        try:
            text = await asyncio.to_thread(self.claw.approve if yes else self.claw.decline)
        except Exception as e:
            log.warning("claw decide failed: %s", type(e).__name__)
            text = BROKEN
        if text:
            self._say("monika", text)
        self.busy = False
        self._set(DeskState.WAITING_YES if self._pending_info() else DeskState.SPEAKING)
        turn_id = self._turn_id
        self._loop.call_later(3.0, self._settle, turn_id)
        # A queued proposal can show next.
        if self.claw is not None and self.claw.current is None:
            threading.Thread(target=self.claw.poll, daemon=True).start()

    def toggle_mute(self) -> None:
        self.muted = not self.muted
        if self.state in (DeskState.IDLE, DeskState.MUTED):
            self._set(DeskState.IDLE)
        else:
            self._bump()

    def listening(self, on: bool) -> None:
        if self.muted or self.busy:
            return
        if on:
            self._set(DeskState.LISTENING)
        elif self.state is DeskState.LISTENING:
            self._set(DeskState.WAITING_YES if self._pending_info() else DeskState.IDLE)

    def voice(self, pcm: bytes) -> None:
        if self.stt is None:
            raise RuntimeError("voice is off")
        if self.muted:
            return
        if self.busy:
            raise Busy()

        async def go():
            self._set(DeskState.THINKING)
            try:
                text = (await asyncio.to_thread(self.stt, pcm) or "").strip()
            except Exception as e:
                log.warning("transcribe failed: %s", type(e).__name__)
                text = ""
            if not text:
                self._say("monika", "Sorry, I didn't catch that.")
                self.busy = False
                self._set(DeskState.WAITING_YES if self._pending_info() else DeskState.IDLE)
                return
            self._say("you", text)
            await self._turn(text)

        self._run(go())

    # ── confirm window ───────────────────────────────────────

    def _start_timer(self) -> None:
        self._cancel_timer()
        self._timer = threading.Timer(self.confirm_window, self._expire)
        self._timer.daemon = True
        self._timer.start()

    def _cancel_timer(self) -> None:
        if self._timer:
            self._timer.cancel()
            self._timer = None

    def _expire(self) -> None:
        if self.busy:
            return
        if self.desk.cancel_pending("timed out"):
            self.pending_deadline = None
            self._say("monika", "Okay, I didn't do it.")
            self._set(DeskState.IDLE)

    def close(self) -> None:
        self._cancel_timer()
        if self.claw is not None:
            self.claw.stop()
        self._loop.call_soon_threadsafe(self._loop.stop)


# ── HTTP ─────────────────────────────────────────────────────────────────────

def build_page(token: str) -> bytes:
    page = PAGE_PATH.read_text(encoding="utf-8")
    page = page.replace("__MONIKA_TOKEN__", token)
    page = page.replace("__MONIKA_FACES__", json.dumps(FACES))
    return page.encode("utf-8")


def make_handler(ctl: DeskController, token: str, allowed_hosts: set[str]):
    page = build_page(token)

    class Handler(BaseHTTPRequestHandler):
        server_version = "MonikaDesk"

        def log_message(self, fmt, *args):  # keep the console quiet
            log.debug("http " + fmt, *args)

        def _send(self, code: int, body: bytes = b"", ctype: str = "application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            if body:
                self.wfile.write(body)

        def _json(self, obj, code: int = 200) -> None:
            self._send(code, json.dumps(obj).encode())

        def _host_ok(self) -> bool:
            return self.headers.get("Host", "") in allowed_hosts

        def _token_ok(self) -> bool:
            return secrets.compare_digest(self.headers.get("X-Monika-Token", ""), token)

        def do_GET(self):
            if not self._host_ok():
                return self._send(HTTPStatus.FORBIDDEN)
            if self.path in ("/", "/index.html"):
                return self._send(200, page, "text/html; charset=utf-8")
            if self.path.startswith("/api/state"):
                if not self._token_ok():
                    return self._send(HTTPStatus.FORBIDDEN)
                since = -1
                if "since=" in self.path:
                    try:
                        since = int(self.path.split("since=", 1)[1].split("&")[0])
                    except ValueError:
                        since = -1
                return self._json(ctl.wait(since) if since >= 0 else ctl.snapshot())
            return self._send(HTTPStatus.NOT_FOUND)

        def do_POST(self):
            if not self._host_ok() or not self._token_ok():
                return self._send(HTTPStatus.FORBIDDEN)
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_VOICE_BYTES:
                return self._send(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            body = self.rfile.read(length) if length else b""
            try:
                if self.path == "/api/voice":
                    ctl.voice(body)
                else:
                    data = json.loads(body or b"{}")
                    if self.path == "/api/ask":
                        ctl.ask(str(data.get("text", "")))
                    elif self.path == "/api/approve":
                        ctl.approve()
                    elif self.path == "/api/decline":
                        ctl.decline()
                    elif self.path == "/api/mute":
                        ctl.toggle_mute()
                    elif self.path == "/api/listen":
                        ctl.listening(bool(data.get("on")))
                    else:
                        return self._send(HTTPStatus.NOT_FOUND)
            except Busy:
                return self._json({"error": "busy"}, HTTPStatus.CONFLICT)
            except (ValueError, RuntimeError) as e:
                return self._json({"error": str(e)}, HTTPStatus.BAD_REQUEST)
            return self._json(ctl.snapshot())

    return Handler


def open_app_window(url: str) -> None:
    """Open the page as an app window: Edge or Chrome with --app, else the default browser."""
    candidates = ["msedge", "chrome", "google-chrome", "chromium", "chromium-browser"]
    if sys.platform == "win32":
        import os

        for base in (os.environ.get("ProgramFiles(x86)", ""), os.environ.get("ProgramFiles", "")):
            candidates += [
                str(Path(base) / "Microsoft/Edge/Application/msedge.exe"),
                str(Path(base) / "Google/Chrome/Application/chrome.exe"),
            ]
    for c in candidates:
        exe = shutil.which(c) or (c if Path(c).is_file() else None)
        if exe:
            try:
                subprocess.Popen([exe, f"--app={url}", "--window-size=1180,760"])
                return
            except OSError:
                continue
    webbrowser.open(url)


def serve(ctl: DeskController, port: int = 0, open_window: bool = True) -> None:
    token = secrets.token_urlsafe(24)
    server = ThreadingHTTPServer(("127.0.0.1", port), None)
    port = server.server_address[1]
    allowed = {f"127.0.0.1:{port}", f"localhost:{port}"}
    server.RequestHandlerClass = make_handler(ctl, token, allowed)
    server.daemon_threads = True
    url = f"http://127.0.0.1:{port}/"
    print(f"Monika is running at {url}  (Ctrl+C to quit)")
    if open_window:
        open_app_window(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        ctl.close()


# ── demo agent ───────────────────────────────────────────────────────────────

class _DemoPending:
    def __init__(self, tool_name: str, preview: str):
        self.tool_name = tool_name
        self.preview = preview
        self.arguments: dict = {}


class DemoDesk:
    """Scripted stand-in for DeskAgent, so the app can be tried with no keys."""

    def __init__(self, delay: float = 0.9):
        self.pending: _DemoPending | None = None
        self.delay = delay

    def cancel_pending(self, reason: str = "timed out") -> bool:
        had = self.pending is not None
        self.pending = None
        return had

    async def handle(self, text: str = "", *, button: bool = False) -> DeskReply:
        await asyncio.sleep(self.delay)
        t = text.lower()
        if self.pending is not None:
            action, self.pending = self.pending, None
            if button or t.startswith(("yes", "yeah", "sure", "ok")):
                return DeskReply(f"Done. {action.preview.split(':', 1)[-1].strip()} is saved. (demo)")
            return DeskReply("Okay, I didn't do it.", stop="cancelled")
        if any(w in t for w in ("task", "todo", "remind")):
            self.pending = _DemoPending("add_task", "Add task: Print the keyboard case")
            return DeskReply("I can add \"Print the keyboard case\" to your tasks. Should I go ahead? (demo)",
                             waiting_for_yes=True)
        if any(w in t for w in ("draft", "reply")):
            self.pending = _DemoPending("draft_reply", "Draft to Alex: Sounds good, see you Thursday.")
            return DeskReply("I drafted: \"Sounds good, see you Thursday.\" Save it as a draft? (demo)",
                             waiting_for_yes=True)
        if any(w in t for w in ("calendar", "today", "schedule")):
            return DeskReply("You have two events today. Photo club at 4 pm and VCSA at 6. (demo)")
        if any(w in t for w in ("mail", "inbox", "email")):
            return DeskReply("Three new emails since yesterday: Hack Club, school, and GitHub. Nothing urgent. (demo)")
        if any(w in t for w in ("pr", "pull", "github")):
            return DeskReply("PR #11 is a draft with no checks yet. (demo)")
        if "break" in t or "error" in t:
            raise RuntimeError("demo error")
        return DeskReply("This is demo mode, so I only know a few things. Try asking about today, "
                         "your inbox, or adding a task. (demo)")


def run_app(desk, *, stt=None, confirm_window_seconds: float = 20.0, model: str = "",
            port: int = 0, open_window: bool = True, claw=None) -> None:
    ctl = DeskController(desk, stt=stt, confirm_window_seconds=confirm_window_seconds, model=model,
                         claw=claw)
    serve(ctl, port=port, open_window=open_window)


def load_stt(model: str, language: str):
    """faster-whisper for push-to-talk, if installed. Returns None otherwise."""
    try:
        from monika.voice.stt import WhisperSTT
    except ImportError:
        return None
    try:
        stt = WhisperSTT(model, language=language)
    except ImportError:
        log.info("Push-to-talk off: pip install faster-whisper to turn it on")
        return None
    return stt.transcribe_bytes
