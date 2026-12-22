"""File-based queue that carries OpenClaw's proposals to Monika's desk app.

Each proposal is one JSON file in <home>/proposals/. The CLI writes them with
status "pending". Only the desk app (monika.claw.bridge) decides them, and it
runs the arguments it read and showed, not whatever the file says later.

<home> defaults to ~/.monika/claw and can be set with MONIKA_CLAW_HOME.
Files are written mode 600.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

DEFAULT_TTL_SECONDS = 15 * 60
WRITE_TOOLS = ("add_task", "draft_reply")
STATUSES = ("pending", "approved", "declined", "expired", "failed")
_ID_RE = re.compile(r"^[0-9a-f]{8}$")


def default_home() -> Path:
    return Path(os.environ.get("MONIKA_CLAW_HOME") or Path.home() / ".monika" / "claw")


def write_private(path: Path, text: str) -> None:
    """Write atomically, readable only by the owner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)
    try:
        os.chmod(path, 0o600)
    except OSError:  # Windows ignores most of this
        pass


@dataclass
class Proposal:
    id: str
    tool: str
    arguments: dict[str, Any]
    preview: str
    created: float
    status: str = "pending"
    result: str = ""
    decided: float | None = None
    source: str = "openclaw"
    extra: dict[str, Any] = field(default_factory=dict)


class ProposalQueue:
    def __init__(self, home: Path | str | None = None, ttl_seconds: float = DEFAULT_TTL_SECONDS,
                 clock: Callable[[], float] = time.time):
        self.home = Path(home) if home else default_home()
        self.dir = self.home / "proposals"
        self.ttl = float(ttl_seconds)
        self.clock = clock

    # ── writing ──────────────────────────────────────────────

    def propose(self, tool: str, arguments: dict[str, Any], preview: str) -> Proposal:
        if tool not in WRITE_TOOLS:
            raise ValueError(f"{tool} is not a write tool")
        p = Proposal(id=secrets.token_hex(4), tool=tool, arguments=dict(arguments),
                     preview=preview, created=self.clock())
        self._save(p)
        return p

    def decide(self, pid: str, status: str, result: str = "") -> Proposal:
        if status not in STATUSES or status == "pending":
            raise ValueError("bad status")
        p = self.get(pid)
        if p is None:
            raise LookupError(pid)
        p.status = status
        p.result = result
        p.decided = self.clock()
        self._save(p)
        return p

    def _save(self, p: Proposal) -> None:
        write_private(self.dir / f"{p.id}.json", json.dumps(asdict(p), indent=2))

    # ── reading ──────────────────────────────────────────────

    def get(self, pid: str) -> Proposal | None:
        if not _ID_RE.match(str(pid or "")):
            return None
        path = self.dir / f"{pid}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return Proposal(**{k: v for k, v in data.items() if k in Proposal.__dataclass_fields__})
        except (OSError, ValueError, TypeError):
            return None

    def all(self) -> list[Proposal]:
        if not self.dir.exists():
            return []
        out = [self.get(f.stem) for f in self.dir.glob("*.json")]
        return sorted((p for p in out if p is not None), key=lambda p: p.created)

    def pending(self) -> list[Proposal]:
        """Pending proposals, oldest first. Marks old ones expired on the way."""
        now = self.clock()
        live = []
        for p in self.all():
            if p.status != "pending":
                continue
            if now - p.created > self.ttl:
                self.decide(p.id, "expired", "Nobody approved it in time, so nothing changed.")
                continue
            live.append(p)
        return live

    def is_expired(self, p: Proposal) -> bool:
        return self.clock() - p.created > self.ttl


class SeenStore:
    """Inbox messages listed by `inbox`, so draft-reply in a later command can use them.

    draft_reply only answers a message Monika listed, same rule as the desk.
    """

    def __init__(self, home: Path | str | None = None):
        self.path = (Path(home) if home else default_home()) / "seen_messages.json"

    def load(self) -> dict[str, dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self, seen: dict[str, dict]) -> None:
        # Keep the newest 50 so the file stays small.
        items = list(seen.items())[-50:]
        write_private(self.path, json.dumps(dict(items), indent=2))
