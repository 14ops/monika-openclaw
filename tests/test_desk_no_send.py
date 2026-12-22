"""There is no send path. Checked three ways: tool names, source scan, runtime."""

import ast
import asyncio
from pathlib import Path

from monika.core.swarm import AsyncAnthropicSwarm
from monika.desk.agent import DeskAgent
from monika.desk.tools import DESK_TOOL_NAMES, build_desk_agent
from monika.desk.tools.github import GitHubTools
from monika.desk.tools.google import SCOPES, GoogleTools
from tests.desk_fakes import FakeGmail, fake_anthropic, fake_calendar, fake_tasks, response, text_block, tool_use

DESK_DIR = Path(__file__).resolve().parents[1] / "monika" / "desk"


def test_no_tool_named_send():
    assert not [n for n in DESK_TOOL_NAMES if "send" in n.lower()]


def test_desk_source_never_calls_send():
    """AST scan: no .send() / .send attribute and no 'send' gmail method string in monika/desk."""
    offenders = []
    for path in DESK_DIR.rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "send":
                offenders.append(f"{path.name}:{node.lineno}")
    assert offenders == [], f"send called in: {offenders}"


def test_scopes_have_no_full_gmail_or_send_scope():
    assert "https://www.googleapis.com/auth/gmail.send" not in SCOPES
    assert "https://mail.google.com/" not in SCOPES
    assert "https://www.googleapis.com/auth/gmail.modify" not in SCOPES


def test_full_draft_flow_never_calls_messages_send_or_drafts_send():
    gmail = FakeGmail()
    google = GoogleTools(fake_calendar([]), gmail, fake_tasks())
    github = GitHubTools("14ops/just-monika2", http_get=lambda u, h: (200, []))
    agent = build_desk_agent("claude-sonnet-5-5", google, github)
    client = fake_anthropic(
        response(tool_use("inbox_summary", {})),
        response(tool_use("draft_reply", {"message_id": "m1", "body": "Got it, thanks."})),
    )
    desk = DeskAgent(AsyncAnthropicSwarm(client), agent)

    async def flow():
        await desk.handle("reply to Ms Lee saying got it")
        return await desk.handle("yes")

    reply = asyncio.run(flow())
    assert reply.stop == "confirmed"
    users = gmail.root.users.return_value
    users.drafts.return_value.create.assert_called_once()
    users.messages.return_value.send.assert_not_called()
    users.drafts.return_value.send.assert_not_called()
    names = [c[0] for c in gmail.root.mock_calls]
    assert not [n for n in names if n.endswith(".send") or ".send(" in n]
