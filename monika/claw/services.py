"""Builds the desk tools for the CLI and the bridge: real Google/GitHub, or demo data.

Demo mode needs no keys or sign-in. Its calendar, inbox and PRs are made up, and
an approved task or draft is written to <home>/demo_tasks.json or demo_drafts.json
so you can see it landed.
"""

from __future__ import annotations

import datetime as dt
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

from monika.claw.queue import write_private
from monika.desk.tools.github import GitHubTools
from monika.desk.tools.google import GoogleTools


@dataclass
class ClawTools:
    google: GoogleTools
    github: GitHubTools


# ── demo services ───────────────────────────────────────────────────────────

class _Req:
    def __init__(self, fn: Callable[[], Any]):
        self._fn = fn

    def execute(self) -> Any:
        return self._fn()


def _append_json(path: Path, item: dict) -> None:
    try:
        items = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        items = []
    items.append(item)
    write_private(path, json.dumps(items, indent=2))


class DemoCalendar:
    def __init__(self, tz: ZoneInfo, now: Callable[[], dt.datetime]):
        self.tz = tz
        self.now = now

    def events(self):
        return self

    def list(self, calendarId, timeMin, timeMax, **_):
        day = dt.datetime.fromisoformat(timeMin).astimezone(self.tz).date()
        today = self.now().astimezone(self.tz).date()

        def at(h, m):
            return dt.datetime.combine(day, dt.time(h, m), self.tz).isoformat()

        if day == today:
            items = [
                {"summary": "Photo club holiday shoot", "start": {"dateTime": at(14, 0)},
                 "end": {"dateTime": at(16, 0)}, "location": "Room B-204"},
                {"summary": "Family Clawmas dinner", "start": {"dateTime": at(18, 30)},
                 "end": {"dateTime": at(21, 0)}},
            ]
        else:
            items = [{"summary": "Wrap gifts", "start": {"date": day.isoformat()}},
                     {"summary": "ConUHacks team call", "start": {"dateTime": at(19, 0)},
                      "end": {"dateTime": at(20, 0)}}]
        return _Req(lambda: {"items": items})


class DemoGmail:
    MESSAGES = [
        {"id": "demo1", "threadId": "dt1", "labelIds": ["INBOX", "UNREAD"],
         "headers": {"From": "Alex Chen <alex@example.com>", "Subject": "Gift exchange on Thursday?",
                     "Message-ID": "<demo1@example.com>"}},
        {"id": "demo2", "threadId": "dt2", "labelIds": ["INBOX"],
         "headers": {"From": "Photo Club <photoclub@example.com>",
                     "Subject": "Holiday shoot: bring a tripod", "Message-ID": "<demo2@example.com>"}},
        {"id": "demo3", "threadId": "dt3", "labelIds": ["INBOX", "UNREAD"],
         "headers": {"From": "GitHub <noreply@github.com>", "Subject": "Review requested on PR #12",
                     "Message-ID": "<demo3@example.com>"}},
    ]

    def __init__(self, home: Path):
        self.home = home

    def users(self):
        return self

    def messages(self):
        return _DemoMessages()

    def drafts(self):
        return _DemoDrafts(self.home)


class _DemoMessages:
    def list(self, **_):
        return _Req(lambda: {"messages": [{"id": m["id"]} for m in DemoGmail.MESSAGES]})

    def get(self, userId, id, **_):
        m = next(x for x in DemoGmail.MESSAGES if x["id"] == id)
        return _Req(lambda: {"id": m["id"], "threadId": m["threadId"], "labelIds": m["labelIds"],
                             "payload": {"headers": [{"name": k, "value": v}
                                                     for k, v in m["headers"].items()]}})


class _DemoDrafts:
    def __init__(self, home: Path):
        self.home = home

    def create(self, userId, body):
        def go():
            _append_json(self.home / "demo_drafts.json",
                         {"thread": body["message"].get("threadId", ""),
                          "saved": dt.datetime.now().isoformat(timespec="seconds")})
            return {"id": "demo-draft"}
        return _Req(go)


class DemoTasks:
    def __init__(self, home: Path):
        self.home = home

    def tasks(self):
        return self

    def insert(self, tasklist, body):
        def go():
            _append_json(self.home / "demo_tasks.json", dict(body))
            return {"id": "demo-task"}
        return _Req(go)


def demo_github_get(url: str, headers: dict):
    if url.endswith("pulls?state=open&per_page=5"):
        return 200, [{"number": 12, "title": "Monika x OpenClaw skill", "draft": True,
                      "head": {"sha": "abc"}, "html_url": "", "user": {"login": "14ops"}}]
    if "/commits/abc/" in url:
        return 200, {"check_runs": [], "total_count": 0, "state": "pending", "statuses": []}
    if url.endswith("pulls/12"):
        return 200, {"number": 12, "title": "Monika x OpenClaw skill", "draft": True,
                     "head": {"sha": "abc"}, "mergeable_state": "clean", "user": {"login": "14ops"}}
    return 404, None


def demo_tools(home: Path, timezone: str = "America/Toronto",
               now: Callable[[], dt.datetime] | None = None) -> ClawTools:
    tz = ZoneInfo(timezone)
    now = now or (lambda: dt.datetime.now(tz))
    google = GoogleTools(DemoCalendar(tz, now), DemoGmail(home), DemoTasks(home),
                         timezone=timezone, now=now)
    github = GitHubTools("14ops/just-monika2", "", http_get=demo_github_get)
    return ClawTools(google, github)


# ── real services ───────────────────────────────────────────────────────────

def real_tools(config_path: str | None = None, secrets_path: str | None = None) -> ClawTools:
    """Same Google sign-in and read-only GitHub token as the desk (docs/desk-v1.md)."""
    from monika.desk.config import load_config, load_env_file
    from monika.desk.tools.google import build_google_services

    if secrets_path:
        load_env_file(secrets_path)
    cfg = load_config(config_path)
    calendar, gmail, tasks = build_google_services(cfg.google_token_path)
    google = GoogleTools(calendar, gmail, tasks, timezone=cfg.timezone)
    github = GitHubTools(cfg.github_repo or "14ops/just-monika2", os.environ.get("GITHUB_TOKEN", ""))
    return ClawTools(google, github)
