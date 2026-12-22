"""Command line OpenClaw runs through the monika-desk skill.

    python -m monika.claw [--demo] calendar [--day tomorrow]
    python -m monika.claw [--demo] inbox [--max 10]
    python -m monika.claw [--demo] prs [--number 12]
    python -m monika.claw [--demo] add-task --title "Buy wrapping paper" [--notes ..] [--due 2026-12-23]
    python -m monika.claw [--demo] draft-reply --message-id demo1 --body "..."
    python -m monika.claw status <id>
    python -m monika.claw pending

Reads print their answer. add-task and draft-reply print a preview and a
proposal id, and change nothing: Seth approves on Monika's desk app
(python -m monika.desk --pc --claw). There is no approve command here on purpose.

Exit codes: 0 ok, 2 bad input or setup, 3 a service error.
"""

from __future__ import annotations

import argparse
import os
import sys

from monika.claw.queue import ProposalQueue, SeenStore, default_home

APPROVE_HINT = ("Nothing has changed yet. Seth has to press Approve on Monika's desk app. "
                "Check later with: status {id}")


def _tools(args):
    from monika.claw.services import demo_tools, real_tools

    if args.demo:
        return demo_tools(args.home)
    return real_tools(args.config, args.secrets)


def _google_with_seen(args):
    tools = _tools(args)
    seen = SeenStore(args.home)
    tools.google.seen_messages.update(seen.load())
    return tools, seen


def cmd_calendar(args) -> str:
    return _tools(args).google.calendar_today(args.day)


def cmd_inbox(args) -> str:
    tools, seen = _google_with_seen(args)
    out = tools.google.inbox_summary(args.max)
    seen.save(tools.google.seen_messages)
    return out


def cmd_prs(args) -> str:
    return _tools(args).github.pr_status(args.number)


def cmd_add_task(args) -> str:
    tools = _tools(args)
    preview = tools.google.add_task_preview(args.title, args.notes, args.due)
    p = ProposalQueue(args.home).propose(
        "add_task", {"title": args.title, "notes": args.notes, "due_date": args.due}, preview)
    return f"Proposed (id {p.id}): {preview}\n" + APPROVE_HINT.format(id=p.id)


def cmd_draft_reply(args) -> str:
    tools, _ = _google_with_seen(args)
    if args.message_id not in tools.google.seen_messages:
        raise LookupError("unknown message id. Run the inbox command first and use an id it listed.")
    preview = tools.google.draft_reply_preview(args.message_id, args.body)
    p = ProposalQueue(args.home).propose(
        "draft_reply", {"message_id": args.message_id, "body": args.body}, preview)
    return f"Proposed (id {p.id}): {preview}\n" + APPROVE_HINT.format(id=p.id)


def cmd_status(args) -> str:
    q = ProposalQueue(args.home)
    q.pending()  # marks expired ones
    p = q.get(args.id)
    if p is None:
        raise LookupError(f"No proposal with id {args.id}.")
    words = {
        "pending": "Still waiting for Seth to approve it on Monika's desk.",
        "approved": "Seth approved it.",
        "declined": "Seth said no, so nothing changed. Don't propose it again unless he asks.",
        "expired": "Nobody approved it in time, so nothing changed.",
        "failed": "Seth approved it, but it failed. Nothing was saved.",
    }
    line = f"{p.id} {p.tool}: {p.status}. {words.get(p.status, '')}"
    if p.result and p.status in ("approved", "failed"):
        line += f" Result: {p.result}"
    return line


def cmd_pending(args) -> str:
    items = ProposalQueue(args.home).pending()
    if not items:
        return "No proposals waiting."
    return "\n".join(f"{p.id} {p.tool}: {p.preview}" for p in items)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python -m monika.claw",
                                 description="Monika's desk tools for OpenClaw")
    ap.add_argument("--demo", action="store_true",
                    help="made-up data, no keys or sign-in (or set MONIKA_CLAW_DEMO=1)")
    ap.add_argument("--home", default=None, help="queue folder (default ~/.monika/claw)")
    ap.add_argument("--config", default=None, help="desk.toml path (real mode)")
    ap.add_argument("--secrets", default=None, help="env file with GITHUB_TOKEN (real mode)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("calendar", help="today's or tomorrow's events")
    s.add_argument("--day", choices=["today", "tomorrow"], default="today")
    s.set_defaults(fn=cmd_calendar)

    s = sub.add_parser("inbox", help="senders and subjects from the last 24 hours")
    s.add_argument("--max", type=int, default=10)
    s.set_defaults(fn=cmd_inbox)

    s = sub.add_parser("prs", help="open pull requests and checks")
    s.add_argument("--number", type=int, default=None)
    s.set_defaults(fn=cmd_prs)

    s = sub.add_parser("add-task", help="propose a Google Task (needs Seth's Approve)")
    s.add_argument("--title", required=True)
    s.add_argument("--notes", default="")
    s.add_argument("--due", default="", help="YYYY-MM-DD")
    s.set_defaults(fn=cmd_add_task)

    s = sub.add_parser("draft-reply", help="propose a Gmail draft reply (needs Seth's Approve)")
    s.add_argument("--message-id", required=True, help="id from the inbox command")
    s.add_argument("--body", required=True)
    s.set_defaults(fn=cmd_draft_reply)

    s = sub.add_parser("status", help="what happened to a proposal")
    s.add_argument("id")
    s.set_defaults(fn=cmd_status)

    s = sub.add_parser("pending", help="proposals still waiting")
    s.set_defaults(fn=cmd_pending)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if os.environ.get("MONIKA_CLAW_DEMO", "").strip() in ("1", "true", "yes"):
        args.demo = True
    args.home = args.home or str(default_home())
    from pathlib import Path

    args.home = Path(args.home)
    try:
        print(args.fn(args))
        return 0
    except (ValueError, LookupError) as e:
        print(f"monika-claw: {e}", file=sys.stderr)
        return 2
    except (FileNotFoundError, ImportError) as e:
        print(f"monika-claw: setup needed: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # service errors: say the type, not secrets
        print(f"monika-claw: {type(e).__name__}: {e}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
