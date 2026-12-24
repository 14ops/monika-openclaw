"""Run a fixed set of desk asks and send every step to Sentry Agent Tracing.

    python -m monika.desk.trace_run                          local model on Ollama
    python -m monika.desk.trace_run --model qwen3.5:9b       pick the Ollama model
    python -m monika.desk.trace_run --backend anthropic      Claude API (ANTHROPIC_API_KEY)
    python -m monika.desk.trace_run --backend scripted       canned model replies, no model needed

The desk tools use demo data (made-up calendar, inbox and PRs), so nothing of
yours is read and an approved task only lands in a local demo file. Set
SENTRY_DSN to send traces. Without it the run still prints the local summary.

Each ask is one trace: invoke_agent > chat / execute_tool spans. The write ask
shows the preview, Monika's question, then the approved write after "yes".
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any

ASKS: list[str] = [
    "What's on my calendar today?",
    "Anything in my inbox I should reply to?",
    "Add a task to buy wrapping paper, due tomorrow.",
    "yes",
    "Are the checks passing on my open PRs?",
    "Reply to Alex that I'm in for the gift exchange on Thursday.",
    "no",
]


# ── scripted model (no model needed) ────────────────────────────────────────

def _call(name: str, args: dict, n: int) -> Any:
    return SimpleNamespace(id=f"call_{n}", type="function",
                           function=SimpleNamespace(name=name, arguments=json.dumps(args)))


def _reply(content: str = "", calls: list | None = None, tokens: tuple[int, int] = (0, 0),
           finish: str | None = None) -> Any:
    message = SimpleNamespace(content=content, tool_calls=calls or None)
    finish = finish or ("tool_calls" if calls else "stop")
    return SimpleNamespace(
        model="scripted", choices=[SimpleNamespace(message=message, finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=tokens[0], completion_tokens=tokens[1]))


def scripted_replies(tomorrow: str) -> list[Any]:
    """Canned replies, in call order, for ASKS. Token counts are made up."""
    return [
        _reply(calls=[_call("calendar_today", {"day": "today"}, 1)], tokens=(1180, 22)),
        _reply("You've got the photo club shoot at 2 and family dinner at 6:30.", tokens=(1290, 31)),
        _reply(calls=[_call("inbox_summary", {"max_results": 10}, 2)], tokens=(1340, 20)),
        _reply("Alex asked about the gift exchange on Thursday. That's the one to answer.",
               tokens=(1520, 34)),
        _reply(calls=[_call("add_task", {"title": "Buy wrapping paper", "due_date": tomorrow}, 3)],
               tokens=(1600, 41)),
        _reply(calls=[_call("pr_status", {}, 4)], tokens=(1720, 15)),
        _reply("PR 12 is a draft and its checks haven't started yet.", tokens=(1810, 28)),
        _reply(calls=[_call("inbox_summary", {"max_results": 5}, 5)], tokens=(1900, 19)),
        _reply(calls=[_call("draft_reply", {"message_id": "demo1",
                                            "body": "I'm in for Thursday!"}, 6)], tokens=(2050, 44)),
    ]


@dataclass
class ScriptedClient:
    """Stands in for AsyncOpenAI. Hands out replies in order."""
    replies: list[Any]
    requests: list[dict] = field(default_factory=list)

    def __post_init__(self):
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._create))

    async def _create(self, **kwargs):
        self.requests.append(kwargs)
        if not self.replies:
            return _reply("I'm out of script.")
        return self.replies.pop(0)


# ── run ─────────────────────────────────────────────────────────────────────

def build(backend: str, model: str, base_url: str, home: Path, tracer):
    from monika.claw.services import demo_tools
    from monika.desk.agent import DeskAgent
    from monika.desk.tools import build_desk_agent

    tools = demo_tools(home)
    agent = build_desk_agent(model, tools.google, tools.github)
    if backend == "anthropic":
        from monika.core.swarm import AsyncAnthropicSwarm

        swarm = AsyncAnthropicSwarm(tracer=tracer)
    else:
        from monika.core.local_swarm import AsyncLocalDeskSwarm

        client = None
        if backend == "scripted":
            import datetime as dt
            tomorrow = (dt.date.today() + dt.timedelta(days=1)).isoformat()
            client = ScriptedClient(scripted_replies(tomorrow))
        swarm = AsyncLocalDeskSwarm(client, base_url=base_url, tracer=tracer,
                                    provider="ollama" if backend == "ollama" else backend)
    return DeskAgent(swarm, agent)


async def run_asks(desk, asks: list[str], out=sys.stdout) -> list[Any]:
    replies = []
    for ask in asks:
        print(f"you: {ask}", file=out)
        reply = await desk.handle(ask)
        print(f"monika: {reply.text}  [{reply.stop}]", file=out)
        replies.append(reply)
    return replies


def main(argv: list[str] | None = None) -> int:
    from monika.core import sentry_tracing

    p = argparse.ArgumentParser(prog="monika-trace-run", description=__doc__.splitlines()[0])
    p.add_argument("--backend", choices=["ollama", "anthropic", "scripted"], default="ollama")
    p.add_argument("--model", default=None,
                   help="model id (default: qwen3.5:9b on Ollama, claude-sonnet-5-5 on Claude)")
    p.add_argument("--ollama-url", default="http://localhost:11434/v1")
    p.add_argument("--home", default=None, help="folder for demo files (default: a temp folder)")
    p.add_argument("--content", action="store_true",
                   help="also send tool arguments and results (demo data only, so it's safe here)")
    p.add_argument("--export", default=None, help="also write the local spans to this JSON file")
    args = p.parse_args(argv)

    model = args.model or {"ollama": "qwen3.5:9b", "anthropic": "claude-sonnet-5-5",
                           "scripted": "scripted"}[args.backend]
    provider = {"ollama": "ollama", "anthropic": "anthropic", "scripted": "scripted"}[args.backend]
    sending = sentry_tracing.init_sentry(release="monika-openclaw@trace-run")
    tracer = sentry_tracing.SentryTracer(provider=provider,
                                         record_content=args.content or sentry_tracing.content_enabled())
    if not sending:
        print("SENTRY_DSN is not set, so traces stay local. Summary at the end.", file=sys.stderr)

    home = Path(args.home) if args.home else Path(tempfile.mkdtemp(prefix="monika-trace-"))
    desk = build(args.backend, model, args.ollama_url, home, tracer)
    try:
        asyncio.run(run_asks(desk, ASKS))
    finally:
        sentry_tracing.flush()
    print("\n" + tracer.format_summary(tracer.summary()))
    if args.export:
        tracer.export_json(args.export)
        print(f"spans written to {args.export}")
    if sending:
        print("Sent. Open Sentry > Insights > AI > Agents to see the traces.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
