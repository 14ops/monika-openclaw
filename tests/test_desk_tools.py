"""Google and GitHub tools with fake services."""

import base64
import datetime as dt
from email import message_from_bytes
from zoneinfo import ZoneInfo

import pytest

from monika.desk.tools import DESK_TOOL_NAMES, WRITE_TOOLS, build_desk_agent
from monika.desk.tools.github import GitHubTools
from monika.desk.tools.google import GoogleTools
from tests.desk_fakes import FakeGmail, fake_calendar, fake_github_http, fake_tasks

TZ = ZoneInfo("America/Toronto")
NOW = dt.datetime(2026, 12, 18, 9, 0, tzinfo=TZ)


def google(**kw):
    kw.setdefault("calendar", fake_calendar([]))
    kw.setdefault("gmail", FakeGmail())
    kw.setdefault("tasks", fake_tasks())
    return GoogleTools(now=lambda: NOW, **kw)


def test_calendar_today_formats_and_queries_day_window():
    cal = fake_calendar([
        {"summary": "Photo club meeting", "start": {"dateTime": "2026-12-18T15:30:00-05:00"},
         "end": {"dateTime": "2026-12-18T16:30:00-05:00"}, "location": "B-201"},
        {"summary": "Winter break", "start": {"date": "2026-12-18"}},
    ])
    out = google(calendar=cal).calendar_today()
    assert "3:30 PM to 4:30 PM: Photo club meeting (B-201)" in out
    assert "all day: Winter break" in out
    kwargs = cal.events.return_value.list.call_args.kwargs
    assert kwargs["calendarId"] == "primary" and kwargs["singleEvents"] is True
    assert kwargs["timeMin"].startswith("2026-12-18T00:00:00")
    assert kwargs["timeMax"].startswith("2026-12-19T00:00:00")


def test_calendar_tomorrow_and_empty():
    cal = fake_calendar([])
    assert google(calendar=cal).calendar_today("tomorrow") == "No events tomorrow."
    assert cal.events.return_value.list.call_args.kwargs["timeMin"].startswith("2026-12-19")
    with pytest.raises(ValueError):
        google().calendar_today("next week")


def test_inbox_summary_metadata_only_no_bodies():
    gmail = FakeGmail()
    g = google(gmail=gmail)
    out = g.inbox_summary()
    assert "id=m1 | from: Ms Lee | subject: Lab report due | unread" in out
    users = gmail.root.users.return_value
    assert users.messages.return_value.list.call_args.kwargs["q"] == "in:inbox newer_than:1d"
    for call in users.messages.return_value.get.call_args_list:
        assert call.kwargs["format"] == "metadata"
    assert "m1" in g.seen_messages


def test_inbox_cap():
    gmail = FakeGmail()
    google(gmail=gmail).inbox_summary(max_results=500)
    assert gmail.root.users.return_value.messages.return_value.list.call_args.kwargs["maxResults"] == 15


def test_add_task_preview_and_run():
    tasks = fake_tasks()
    g = google(tasks=tasks)
    assert g.add_task_preview("Buy solder", due_date="2026-12-20") == \
        'I\'ll add the task "Buy solder" due Sunday December 20.'
    tasks.tasks.return_value.insert.assert_not_called()
    assert g.add_task("Buy solder", due_date="2026-12-20") == 'Added the task "Buy solder".'
    kwargs = tasks.tasks.return_value.insert.call_args.kwargs
    assert kwargs["tasklist"] == "@default"
    assert kwargs["body"] == {"title": "Buy solder", "due": "2026-12-20T00:00:00.000Z"}


def test_add_task_rejects_bad_input():
    g = google()
    with pytest.raises(ValueError):
        g.add_task_preview("")
    with pytest.raises(ValueError):
        g.add_task_preview("x", due_date="friday")


def test_draft_reply_requires_seen_message():
    g = google()
    with pytest.raises(ValueError, match="inbox_summary"):
        g.draft_reply_preview("m1", "Thanks")


def test_draft_reply_builds_threaded_draft_to_sender():
    gmail = FakeGmail()
    g = google(gmail=gmail)
    g.inbox_summary()
    preview = g.draft_reply_preview("m1", "Thanks, I'll hand it in Monday.")
    assert "Ms Lee" in preview and "won't send" in preview
    assert g.draft_reply("m1", "Thanks, I'll hand it in Monday.").startswith("Saved the draft")
    create = gmail.root.users.return_value.drafts.return_value.create
    body = create.call_args.kwargs["body"]
    assert body["message"]["threadId"] == "t1"
    mime = message_from_bytes(base64.urlsafe_b64decode(body["message"]["raw"]))
    assert mime["To"] == "lee@example.com"
    assert mime["Subject"] == "Re: Lab report due"
    assert mime["In-Reply-To"] == "<abc@example.com>"


def test_draft_body_limits():
    g = google()
    g.inbox_summary()
    with pytest.raises(ValueError):
        g.draft_reply_preview("m1", "   ")
    with pytest.raises(ValueError):
        g.draft_reply_preview("m1", "x" * 3000)


def github(routes):
    return GitHubTools("14ops/just-monika2", "tok", http_get=fake_github_http(routes))


def test_pr_status_lists_open_prs_with_checks():
    gh = github({
        "pulls?state=open&per_page=5": (200, [{"number": 10, "title": "Desk v1", "state": "open", "draft": True,
                                               "user": {"login": "claude"}, "head": {"sha": "abc"}}]),
        "commits/abc/check-runs?per_page=50": (200, {"check_runs": [
            {"status": "completed", "conclusion": "success", "name": "tests"},
            {"status": "completed", "conclusion": "failure", "name": "lint"},
            {"status": "in_progress", "name": "build"}]}),
        "commits/abc/status": (200, {"statuses": []}),
    })
    out = gh.pr_status()
    assert "#10 Desk v1 | draft | by claude | checks: 1 passed, 1 failed, 1 running (failed: lint)" in out


def test_pr_status_only_reads_configured_repo_with_get():
    http = fake_github_http({"pulls/9": (200, {"number": 9, "title": "x", "merged": True, "head": {}})})
    gh = GitHubTools("14ops/just-monika2", "tok", http_get=http)
    assert "merged" in gh.pr_status(9)
    for url, headers in http.calls:
        assert url.startswith("https://api.github.com/repos/14ops/just-monika2/")
        assert headers["Authorization"] == "Bearer tok"


def test_pr_status_errors():
    with pytest.raises(PermissionError):
        github({"pulls/1": (401, None)}).pr_status(1)
    with pytest.raises(LookupError):
        github({}).pr_status(1)
    with pytest.raises(ValueError):
        GitHubTools("not a repo")


def test_build_desk_agent_registers_exactly_five_tools():
    agent = build_desk_agent("claude-sonnet-5-5", google(), github({}))
    assert tuple(t["function"]["name"] for t in agent.tools) == DESK_TOOL_NAMES
    assert set(agent.write_previews) == set(WRITE_TOOLS) == {"add_task", "draft_reply"}
    assert "Untrusted data" in agent.instructions and "Work Mode" in agent.instructions
