"""PC app: controller state, approvals, confirm window and the local HTTP guard."""

import http.client
import json
import threading
import time
from http.server import ThreadingHTTPServer

import pytest

from monika.desk.agent import DeskReply
from monika.desk.faces import FACES
from monika.desk.hardware import DeskState
from monika.desk.pc_app import STATE_FACE, Busy, DemoDesk, DeskController, build_page, make_handler


class FakeDesk:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.pending = None
        self.cancelled = []

    async def handle(self, text="", *, button=False):
        self.calls.append((text, button))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if reply.waiting_for_yes:
            self.pending = type("P", (), {"tool_name": "add_task", "preview": "Add task: X"})()
        else:
            self.pending = None
        return reply

    def cancel_pending(self, reason="timed out"):
        if self.pending is None:
            return False
        self.cancelled.append(reason)
        self.pending = None
        return True


def settle(ctl, timeout=2.0):
    end = time.time() + timeout
    while ctl.busy and time.time() < end:
        time.sleep(0.01)
    assert not ctl.busy


def test_every_state_has_a_face():
    for state in DeskState:
        assert STATE_FACE[state] in FACES


def test_ask_adds_messages_and_speaks():
    ctl = DeskController(FakeDesk([DeskReply("Photo club at 4.")]))
    ctl.ask("what's today")
    settle(ctl)
    snap = ctl.snapshot()
    assert [m["role"] for m in snap["messages"]] == ["you", "monika"]
    assert snap["messages"][1]["text"] == "Photo club at 4."
    assert snap["state"] == "speaking"
    ctl.close()


def test_busy_rejects_second_ask():
    desk = DemoDesk(delay=0.3)
    ctl = DeskController(desk)
    ctl.ask("hi")
    with pytest.raises(Busy):
        ctl.ask("again")
    settle(ctl)
    ctl.close()


def test_preview_shows_approval_and_approve_runs_it():
    desk = FakeDesk([DeskReply("Add it?", waiting_for_yes=True), DeskReply("Added.")])
    ctl = DeskController(desk)
    ctl.ask("add a task")
    settle(ctl)
    snap = ctl.snapshot()
    assert snap["state"] == "waiting_yes"
    assert snap["pending"]["label"] == "Add a task"
    assert snap["pending"]["preview"] == "Add task: X"
    ctl.approve()
    settle(ctl)
    assert desk.calls[-1] == ("", True)
    assert ctl.snapshot()["pending"] is None
    ctl.close()


def test_decline_says_no():
    desk = FakeDesk([DeskReply("Add it?", waiting_for_yes=True), DeskReply("Okay, I didn't do it.")])
    ctl = DeskController(desk)
    ctl.ask("add a task")
    settle(ctl)
    ctl.decline()
    settle(ctl)
    assert desk.calls[-1] == ("no", False)
    ctl.close()


def test_preview_times_out():
    desk = FakeDesk([DeskReply("Add it?", waiting_for_yes=True)])
    ctl = DeskController(desk, confirm_window_seconds=0.1)
    ctl.ask("add a task")
    settle(ctl)
    time.sleep(0.4)
    assert desk.cancelled == ["timed out"]
    assert ctl.snapshot()["messages"][-1]["text"] == "Okay, I didn't do it."
    ctl.close()


def test_agent_error_shows_error():
    ctl = DeskController(FakeDesk([RuntimeError("boom")]))
    ctl.ask("hi")
    settle(ctl)
    assert ctl.snapshot()["state"] == "error"
    ctl.close()


def test_mute_and_voice():
    heard = []
    ctl = DeskController(FakeDesk([DeskReply("Hi!")]), stt=lambda pcm: heard.append(pcm) or "hello")
    ctl.toggle_mute()
    assert ctl.snapshot()["state"] == "muted"
    ctl.voice(b"\0\0" * 100)
    assert heard == [], "muted mic is not used"
    ctl.toggle_mute()
    ctl.voice(b"\0\0" * 100)
    settle(ctl)
    assert [m["text"] for m in ctl.snapshot()["messages"]] == ["hello", "Hi!"]
    ctl.close()


def test_page_has_token_and_faces():
    page = build_page("tok123").decode()
    assert '"tok123"' in page and "__MONIKA" not in page


@pytest.fixture
def server():
    ctl = DeskController(FakeDesk([DeskReply("Hi!")]))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), None)
    port = srv.server_address[1]
    srv.RequestHandlerClass = make_handler(ctl, "secret", {f"127.0.0.1:{port}"})
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield port, ctl
    srv.shutdown()
    ctl.close()


def req(port, method, path, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    c.request(method, path, body=body, headers=headers or {})
    r = c.getresponse()
    return r.status, r.read()


def test_http_needs_token_and_host(server):
    port, ctl = server
    assert req(port, "GET", "/")[0] == 200
    assert req(port, "GET", "/api/state")[0] == 403
    assert req(port, "POST", "/api/ask", b'{"text":"hi"}')[0] == 403
    bad_host = {"X-Monika-Token": "secret", "Host": "evil.example"}
    assert req(port, "POST", "/api/ask", b'{"text":"hi"}', bad_host)[0] == 403
    ok = {"X-Monika-Token": "secret", "Content-Type": "application/json"}
    status, body = req(port, "POST", "/api/ask", b'{"text":"hi"}', ok)
    assert status == 200
    settle(ctl)
    status, body = req(port, "GET", "/api/state", headers=ok)
    assert json.loads(body)["messages"][-1]["text"] == "Hi!"
