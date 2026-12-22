"""Google tools: calendar_today, inbox_summary, add_task, draft_reply.

Services are injected so tests run with fakes and no Google library.
The Gmail code only calls users().messages().list/get and
users().drafts().create. There is no send call anywhere in this package,
and tests/test_desk_no_send.py checks that.
"""

from __future__ import annotations

import base64
import datetime as dt
import os
import re
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

SCOPES = [
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    "https://www.googleapis.com/auth/tasks",
]

MAX_INBOX = 15
MAX_TITLE = 200
MAX_DRAFT_BODY = 2000
_HEADERS = ["From", "Subject", "Date", "Message-ID", "References"]


def _clean(text: str, limit: int = 300) -> str:
    """One line, no control characters, capped length."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()
    return text[:limit]


class GoogleTools:
    def __init__(
        self,
        calendar: Any = None,
        gmail: Any = None,
        tasks: Any = None,
        timezone: str = "America/Toronto",
        now: Callable[[], dt.datetime] | None = None,
    ):
        self.calendar = calendar
        self.gmail = gmail
        self.tasks = tasks
        self.tz = ZoneInfo(timezone)
        self._now = now or (lambda: dt.datetime.now(self.tz))
        # Messages listed by inbox_summary this session. draft_reply only
        # answers these, so a reply always goes to a real sender he heard about.
        self.seen_messages: dict[str, dict] = {}

    # ── reads ──────────────────────────────────────────────────────

    def calendar_today(self, day: str = "today") -> str:
        """List events for today or tomorrow from the primary calendar."""
        if day not in ("today", "tomorrow"):
            raise ValueError("day must be 'today' or 'tomorrow'")
        now = self._now().astimezone(self.tz)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        if day == "tomorrow":
            start += dt.timedelta(days=1)
        end = start + dt.timedelta(days=1)
        resp = self.calendar.events().list(
            calendarId="primary",
            timeMin=start.isoformat(),
            timeMax=end.isoformat(),
            singleEvents=True,
            orderBy="startTime",
            maxResults=25,
        ).execute()
        items = resp.get("items", [])
        if not items:
            return f"No events {day}."
        lines = []
        for ev in items:
            title = _clean(ev.get("summary") or "(no title)", 120)
            s = ev.get("start", {})
            if "dateTime" in s:
                when = dt.datetime.fromisoformat(s["dateTime"]).astimezone(self.tz)
                e = ev.get("end", {}).get("dateTime")
                end_t = dt.datetime.fromisoformat(e).astimezone(self.tz) if e else None
                span = _fmt_time(when) + (f" to {_fmt_time(end_t)}" if end_t else "")
            else:
                span = "all day"
            loc = _clean(ev.get("location", ""), 80)
            lines.append(f"{span}: {title}" + (f" ({loc})" if loc else ""))
        return f"{len(items)} events {day}:\n" + "\n".join(lines)

    def inbox_summary(self, max_results: int = 10) -> str:
        """Senders and subjects of inbox mail from the last 24 hours. No bodies."""
        max_results = max(1, min(int(max_results), MAX_INBOX))
        users = self.gmail.users()
        resp = users.messages().list(
            userId="me", q="in:inbox newer_than:1d", maxResults=max_results
        ).execute()
        ids = [m["id"] for m in resp.get("messages", [])]
        if not ids:
            return "No new mail in the last 24 hours."
        lines = []
        for mid in ids:
            msg = users.messages().get(
                userId="me", id=mid, format="metadata", metadataHeaders=_HEADERS
            ).execute()
            headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
            sender = headers.get("from", "")
            subject = headers.get("subject", "(no subject)")
            self.seen_messages[mid] = {
                "from": sender,
                "subject": subject,
                "message_id": headers.get("message-id", ""),
                "references": headers.get("references", ""),
                "thread_id": msg.get("threadId", ""),
            }
            unread = "UNREAD" in msg.get("labelIds", [])
            name, addr = parseaddr(sender)
            who = _clean(name or addr, 80)
            lines.append(f"id={mid} | from: {who} | subject: {_clean(subject, 150)}"
                         + (" | unread" if unread else ""))
        return f"{len(ids)} messages in the last 24 hours:\n" + "\n".join(lines)

    # ── add_task (write) ───────────────────────────────────────────

    def add_task_preview(self, title: str, notes: str = "", due_date: str = "") -> str:
        title, notes, due = self._check_task(title, notes, due_date)
        when = f" due {due.strftime('%A %B')} {due.day}" if due else ""
        return f"I'll add the task \"{title}\"{when}."

    def add_task(self, title: str, notes: str = "", due_date: str = "") -> str:
        title, notes, due = self._check_task(title, notes, due_date)
        body: dict[str, Any] = {"title": title}
        if notes:
            body["notes"] = notes
        if due:
            # Google Tasks keeps only the date part of due.
            body["due"] = f"{due.isoformat()}T00:00:00.000Z"
        created = self.tasks.tasks().insert(tasklist="@default", body=body).execute()
        return f"Added the task \"{title}\"." if created.get("id") else "The task was not added."

    @staticmethod
    def _check_task(title: str, notes: str, due_date: str):
        title = _clean(title, MAX_TITLE)
        if not title:
            raise ValueError("title is empty")
        notes = str(notes or "")[:1000]
        due = None
        if due_date:
            try:
                due = dt.date.fromisoformat(str(due_date)[:10])
            except ValueError:
                raise ValueError("due_date must be YYYY-MM-DD") from None
        return title, notes, due

    # ── draft_reply (write) ────────────────────────────────────────

    def draft_reply_preview(self, message_id: str, body: str) -> str:
        meta, body = self._check_draft(message_id, body)
        name, addr = parseaddr(meta["from"])
        return (f"I'll save a draft reply to {_clean(name or addr, 80)} about "
                f"\"{_clean(meta['subject'], 120)}\". It says: {_clean(body, 600)}. "
                "It stays in your drafts. I won't send it.")

    def draft_reply(self, message_id: str, body: str) -> str:
        meta, body = self._check_draft(message_id, body)
        msg = EmailMessage()
        _, to_addr = parseaddr(meta["from"])
        msg["To"] = to_addr
        subject = meta["subject"] or ""
        msg["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
        if meta["message_id"]:
            msg["In-Reply-To"] = meta["message_id"]
            refs = (meta["references"] + " " + meta["message_id"]).strip()
            msg["References"] = refs
        msg.set_content(body)
        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        draft_body: dict[str, Any] = {"message": {"raw": raw}}
        if meta["thread_id"]:
            draft_body["message"]["threadId"] = meta["thread_id"]
        created = self.gmail.users().drafts().create(userId="me", body=draft_body).execute()
        if not created.get("id"):
            return "The draft was not saved."
        return "Saved the draft in your Gmail drafts. It was not sent."

    def _check_draft(self, message_id: str, body: str):
        meta = self.seen_messages.get(str(message_id))
        if meta is None:
            raise ValueError("unknown message_id. Call inbox_summary first and use an id from it.")
        _, addr = parseaddr(meta["from"])
        if "@" not in addr:
            raise ValueError("that message has no reply address")
        body = str(body or "").strip()
        if not body:
            raise ValueError("body is empty")
        if len(body) > MAX_DRAFT_BODY:
            raise ValueError(f"body is longer than {MAX_DRAFT_BODY} characters")
        return meta, body


def _fmt_time(t: dt.datetime) -> str:
    hour = t.hour % 12 or 12
    suffix = "AM" if t.hour < 12 else "PM"
    return f"{hour}:{t.minute:02d} {suffix}"


# ── real services (Pi only) ───────────────────────────────────────────────────

def build_google_services(token_path: Path | str):
    """Build calendar, gmail and tasks clients from the saved OAuth token.

    Imports the Google libraries lazily so tests and the text REPL with fakes
    do not need them.
    """
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    token_path = Path(token_path)
    if not token_path.exists():
        raise FileNotFoundError(
            f"No Google token at {token_path}. Run: python -m monika.desk.auth on a computer with a browser.")
    creds = Credentials.from_authorized_user_file(str(token_path), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            write_private(token_path, creds.to_json())
        else:
            raise RuntimeError("Google token is invalid. Run python -m monika.desk.auth again.")
    kw = {"credentials": creds, "cache_discovery": False}
    return build("calendar", "v3", **kw), build("gmail", "v1", **kw), build("tasks", "v1", **kw)


def write_private(path: Path | str, text: str) -> None:
    """Write a file readable only by its owner (mode 600)."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(path, 0o600)
