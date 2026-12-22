# Monika x OpenClaw

OpenClaw does the legwork. Monika's face on your desk asks you before anything changes.

Built for the DEV OpenClaw Challenge, Round 2 (All I Want for Clawmas track).

You message OpenClaw from Telegram, Discord or another chat app. With the `monika-desk`
skill it reads your calendar, inbox senders and subjects, and GitHub PR checks, and plans
the job. A change (a Google Task, a Gmail reply draft) can only be proposed. Monika's desk app
on your PC shows the preview with Approve and Not now, and only your press runs it.

## Try it with demo data (no keys)

Python 3.11 or newer.

```
python -m monika.desk --pc --demo --claw
```

In a second terminal, act like OpenClaw:

```
export MONIKA_CLAW_DEMO=1        # Windows: set MONIKA_CLAW_DEMO=1
python -m monika.claw calendar
python -m monika.claw inbox
python -m monika.claw add-task --title "Buy wrapping paper" --due 2026-12-23
python -m monika.claw draft-reply --message-id demo1 --body "I'm in for Thursday!"
python -m monika.claw status <id>
```

Approve or decline on Monika's desk. Approved demo tasks and drafts land in
`~/.monika/claw/demo_tasks.json` and `demo_drafts.json`.

## Hook it up to OpenClaw

See [docs/openclaw-challenge.md](docs/openclaw-challenge.md). The skill is
[skills/monika-desk/SKILL.md](skills/monika-desk/SKILL.md).

## Trace it with Sentry

Every ask, model call and tool call can go to Sentry Agent Tracing, including
runs on a local Ollama model. Built for the DEV Sentry Agent Tracing Challenge.

```
pip install -e ".[sentry]"
export SENTRY_DSN="https://...your DSN..."      # Windows: $env:SENTRY_DSN = "..."
python -m monika.desk.trace_run --model qwen3.5:9b --content
```

See [docs/sentry-agent-tracing.md](docs/sentry-agent-tracing.md).

## Safety

- The agent has no approve command. It can only create pending proposals.
- The desk app rebuilds each preview from the arguments and runs exactly those on Approve.
- Proposals expire after 15 minutes. No send path: drafts stay in Gmail drafts.
- Reads return senders and subjects only, never email bodies.

## Tests

```
pip install pytest pytest-asyncio openai sentry-sdk
python -m pytest tests
```

## Where it came from

The desk companion (`monika/desk`) comes from my Just Monika project, built earlier in
December 2026. The OpenClaw parts (`monika/claw`, the skill, and the desk app's OpenClaw
approvals) were built for the OpenClaw challenge. The local-model loop
(`monika/core/local_swarm.py`), the Sentry spans (`monika/core/sentry_tracing.py`) and the
trace run (`monika/desk/trace_run.py`) were built for the Sentry challenge.
