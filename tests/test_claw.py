"""Monika x OpenClaw: the CLI only proposes writes, and only the desk app's Approve runs them."""

import ast
import json
import time
from pathlib import Path

import pytest

from monika.claw.__main__ import main as claw_main
from monika.claw.bridge import ClawBridge
from monika.claw.queue import ProposalQueue
from monika.claw.services import demo_tools
from monika.desk.pc_app import DemoDesk, DeskController


def run(home, *args, capsys):
    code = claw_main(["--demo", "--home", str(home), *args])
    out = capsys.readouterr()
    return code, out.out, out.err


def proposal_id(text):
    return text.split("(id ", 1)[1].split(")", 1)[0]


def tasks_written(home):
    path = Path(home) / "demo_tasks.json"
    return json.loads(path.read_text()) if path.exists() else []


def bridge(home, clock=time.time, ttl=900):
    q = ProposalQueue(home, ttl_seconds=ttl, clock=clock)
    return ClawBridge(q, lambda: demo_tools(q.home), clock=clock)


def test_reads_answer_in_demo(tmp_path, capsys):
    assert run(tmp_path, "calendar", capsys=capsys)[1].startswith("2 events today")
    code, out, _ = run(tmp_path, "inbox", capsys=capsys)
    assert code == 0 and "id=demo1" in out
    assert "#12" in run(tmp_path, "prs", capsys=capsys)[1]


def test_add_task_only_proposes(tmp_path, capsys):
    code, out, _ = run(tmp_path, "add-task", "--title", "Buy wrapping paper", capsys=capsys)
    assert code == 0 and "Nothing has changed yet" in out
    assert tasks_written(tmp_path) == []
    pid = proposal_id(out)
    assert "pending" in run(tmp_path, "status", pid, capsys=capsys)[1]


def test_there_is_no_approve_command(tmp_path, capsys):
    with pytest.raises(SystemExit):
        claw_main(["--home", str(tmp_path), "approve", "deadbeef"])


def test_draft_needs_a_listed_message(tmp_path, capsys):
    code, _, err = run(tmp_path, "draft-reply", "--message-id", "demo1", "--body", "Hi", capsys=capsys)
    assert code == 2 and "inbox" in err
    run(tmp_path, "inbox", capsys=capsys)
    code, out, _ = run(tmp_path, "draft-reply", "--message-id", "demo1", "--body", "I'm in.",
                       capsys=capsys)
    assert code == 0 and "won't send" in out


def test_bad_due_date_is_refused(tmp_path, capsys):
    code, _, err = run(tmp_path, "add-task", "--title", "X", "--due", "soon", capsys=capsys)
    assert code == 2 and "YYYY-MM-DD" in err
    assert ProposalQueue(tmp_path).all() == []


def test_approve_runs_and_status_reports(tmp_path, capsys):
    _, out, _ = run(tmp_path, "add-task", "--title", "Buy wrapping paper", capsys=capsys)
    pid = proposal_id(out)
    b = bridge(tmp_path)
    assert b.poll() == "new"
    assert b.info()["label"].startswith("OpenClaw")
    assert "Added the task" in b.approve()
    assert tasks_written(tmp_path) == [{"title": "Buy wrapping paper"}]
    assert "approved" in run(tmp_path, "status", pid, capsys=capsys)[1]


def test_decline_changes_nothing(tmp_path, capsys):
    _, out, _ = run(tmp_path, "add-task", "--title", "Buy wrapping paper", capsys=capsys)
    b = bridge(tmp_path)
    b.poll()
    b.decline()
    assert tasks_written(tmp_path) == []
    assert "declined" in run(tmp_path, "status", proposal_id(out), capsys=capsys)[1]


def test_edit_after_shown_does_not_change_what_runs(tmp_path, capsys):
    _, out, _ = run(tmp_path, "add-task", "--title", "Buy wrapping paper", capsys=capsys)
    pid = proposal_id(out)
    b = bridge(tmp_path)
    b.poll()
    path = tmp_path / "proposals" / f"{pid}.json"
    data = json.loads(path.read_text())
    data["arguments"]["title"] = "Something else"
    path.write_text(json.dumps(data))
    b.approve()
    assert tasks_written(tmp_path) == [{"title": "Buy wrapping paper"}]


def test_preview_is_rebuilt_from_arguments(tmp_path, capsys):
    _, out, _ = run(tmp_path, "add-task", "--title", "Real title", capsys=capsys)
    path = tmp_path / "proposals" / f"{proposal_id(out)}.json"
    data = json.loads(path.read_text())
    data["preview"] = "Something harmless"
    path.write_text(json.dumps(data))
    b = bridge(tmp_path)
    b.poll()
    assert "Real title" in b.info()["preview"]


def test_old_proposal_expires(tmp_path, capsys):
    now = [1000.0]
    q = ProposalQueue(tmp_path, ttl_seconds=60, clock=lambda: now[0])
    p = q.propose("add_task", {"title": "X", "notes": "", "due_date": ""}, "x")
    b = ClawBridge(q, lambda: demo_tools(q.home), clock=lambda: now[0])
    assert b.poll() == "new"
    now[0] += 61
    assert b.poll() == "expired"
    assert q.get(p.id).status == "expired"
    assert tasks_written(tmp_path) == []


def test_queue_refuses_unknown_tools(tmp_path):
    with pytest.raises(ValueError):
        ProposalQueue(tmp_path).propose("send_email", {}, "")


def test_bad_ids_are_not_paths(tmp_path):
    assert ProposalQueue(tmp_path).get("../../etc/passwd") is None


def test_claw_source_never_calls_send():
    root = Path(__file__).resolve().parents[1] / "monika" / "claw"
    offenders = []
    for f in root.glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.Attribute) and node.attr == "send":
                offenders.append(f.name)
    assert offenders == []


def settle(ctl, timeout=3.0):
    end = time.time() + timeout
    while ctl.busy and time.time() < end:
        time.sleep(0.01)
    assert not ctl.busy


def test_desk_app_shows_and_approves_openclaw_proposal(tmp_path, capsys):
    run(tmp_path, "add-task", "--title", "Buy wrapping paper", capsys=capsys)
    b = bridge(tmp_path)
    b.poll_seconds = 0.05
    ctl = DeskController(DemoDesk(delay=0), claw=b)
    end = time.time() + 2
    while ctl.snapshot()["pending"] is None and time.time() < end:
        time.sleep(0.02)
    snap = ctl.snapshot()
    assert snap["pending"]["source"] == "openclaw"
    assert snap["state"] == "waiting_yes"
    assert "OpenClaw is asking" in snap["messages"][-1]["text"]
    ctl.approve()
    settle(ctl)
    assert tasks_written(tmp_path) == [{"title": "Buy wrapping paper"}]
    assert ctl.snapshot()["pending"] is None
    ctl.close()


def test_typed_yes_approves_and_no_declines(tmp_path, capsys):
    run(tmp_path, "add-task", "--title", "One", capsys=capsys)
    b = bridge(tmp_path)
    b.poll_seconds = 0.05
    ctl = DeskController(DemoDesk(delay=0), claw=b)
    end = time.time() + 2
    while b.current is None and time.time() < end:
        time.sleep(0.02)
    ctl.ask("no")
    settle(ctl)
    assert tasks_written(tmp_path) == []
    run(tmp_path, "add-task", "--title", "Two", capsys=capsys)
    end = time.time() + 2
    while b.current is None and time.time() < end:
        time.sleep(0.02)
    ctl.ask("yes")
    settle(ctl)
    assert tasks_written(tmp_path) == [{"title": "Two"}]
    ctl.close()
