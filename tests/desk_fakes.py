"""Fakes for desk tests: Anthropic client, Google services, GitHub HTTP."""

from __future__ import annotations

import copy
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock


def text_block(text):
    return SimpleNamespace(type="text", text=text)


def tool_use(name, input, id=None):
    tool_use.n = getattr(tool_use, "n", 0) + 1
    return SimpleNamespace(type="tool_use", id=id or f"toolu_{tool_use.n}", name=name, input=input)


def response(*blocks, stop_reason=None, input_tokens=100, output_tokens=20, cache_read=0):
    if stop_reason is None:
        stop_reason = "tool_use" if any(b.type == "tool_use" for b in blocks) else "end_turn"
    usage = SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens,
                            cache_read_input_tokens=cache_read, cache_creation_input_tokens=0)
    return SimpleNamespace(content=list(blocks), stop_reason=stop_reason, usage=usage)


def fake_anthropic(*responses):
    """Client whose messages.create and beta.messages.create return responses in order."""
    queue = list(responses)

    async def create(**kwargs):
        # Snapshot like the real SDK, which serializes the request at call time.
        client.calls.append(copy.deepcopy(kwargs))
        return queue.pop(0)

    client = SimpleNamespace(calls=[])
    client.messages = SimpleNamespace(create=AsyncMock(side_effect=create))
    client.beta = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(side_effect=create)))
    return client


class FakeGmail:
    """Gmail users() resource with messages().list/get and drafts().create.

    Every attribute access is recorded through MagicMock, so tests can assert
    that send was never called on anything.
    """

    def __init__(self, messages: list[dict] | None = None):
        self.root = MagicMock(name="gmail")
        self.messages = messages if messages is not None else [
            {"id": "m1", "threadId": "t1", "labelIds": ["UNREAD", "INBOX"],
             "headers": {"From": "Ms Lee <lee@example.com>", "Subject": "Lab report due",
                         "Message-ID": "<abc@example.com>", "Date": "Thu, 17 Dec 2026 10:00:00 -0500"}},
            {"id": "m2", "threadId": "t2", "labelIds": ["INBOX"],
             "headers": {"From": "github <noreply@github.com>", "Subject": "PR #9 merged",
                         "Message-ID": "<gh@x>"}},
        ]
        users = self.root.users.return_value
        users.messages.return_value.list.return_value.execute.return_value = {
            "messages": [{"id": m["id"]} for m in self.messages]}

        def get(userId, id, format, metadataHeaders):
            m = next(x for x in self.messages if x["id"] == id)
            req = MagicMock()
            req.execute.return_value = {
                "id": id, "threadId": m["threadId"], "labelIds": m["labelIds"],
                "payload": {"headers": [{"name": k, "value": v} for k, v in m["headers"].items()]}}
            return req

        users.messages.return_value.get.side_effect = get
        users.drafts.return_value.create.return_value.execute.return_value = {"id": "d1"}

    def users(self):
        return self.root.users()


def fake_calendar(items):
    cal = MagicMock(name="calendar")
    cal.events.return_value.list.return_value.execute.return_value = {"items": items}
    return cal


def fake_tasks():
    t = MagicMock(name="tasks")
    t.tasks.return_value.insert.return_value.execute.return_value = {"id": "task1"}
    return t


def fake_github_http(routes: dict):
    """routes: path suffix -> (status, json). Records every URL and method."""
    calls = []

    def get(url, headers):
        calls.append((url, headers))
        for suffix, result in routes.items():
            if url.endswith(suffix):
                return result
        return 404, None

    get.calls = calls
    return get
