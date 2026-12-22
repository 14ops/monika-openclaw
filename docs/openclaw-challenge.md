# Monika x OpenClaw (DEV OpenClaw Challenge, Round 2)

OpenClaw does the legwork. Monika's face on the desk asks Seth before anything changes.

- Deadline: December 23, 2026, 11:59 PM PST (December 24, 2:59 AM Toronto time).
- Track: All I Want for Clawmas (personal and holiday tasks that save time).
- Rules page: https://dev.to/challenges/openclaw-2026-12-16

## What it does

You message OpenClaw from Telegram, Discord or any chat it's connected to. With the
`monika-desk` skill it can read your calendar, inbox senders and subjects, and PR checks,
and plan a job across them. When the job needs a change (a Google Task, a Gmail reply draft),
OpenClaw can only propose it. Monika's desk app on your PC lights up, says the preview, and
shows Approve and Not now. Only your press runs it. OpenClaw checks `status` and tells you
what happened.

## Pieces

- `skills/monika-desk/SKILL.md`: the OpenClaw skill.
- `monika/claw/__main__.py`: `python -m monika.claw`, the commands the skill runs.
- `monika/claw/queue.py`: proposals as JSON files in `~/.monika/claw/proposals` (mode 600).
- `monika/claw/bridge.py`: shows proposals in the desk app and runs them only on Approve.
- `monika/claw/services.py`: the real Google and GitHub tools from the desk, or demo data.
- `monika/desk/pc_app.py`: `--claw` adds OpenClaw proposals to the approvals card.
- `tests/test_claw.py`: 15 tests.

## Safety

- No approve command exists. The CLI can only create pending proposals.
- The desk app rebuilds the preview from the arguments, keeps those arguments in memory, and
  runs exactly them on Approve. Editing the file after it shows changes nothing.
- Proposals expire after 15 minutes. Declined and expired ones change nothing.
- No send path. Drafts stay in Gmail drafts. `tests/test_claw.py` scans `monika/claw` for `.send`.
- Reads only return senders and subjects, never email bodies, same as the desk.

## Run it (demo data, no keys)

```
py -m monika.desk --pc --demo --claw
```
In a second terminal, act like OpenClaw:
```
set MONIKA_CLAW_DEMO=1
py -m monika.claw inbox
py -m monika.claw add-task --title "Buy wrapping paper" --due 2026-12-23
py -m monika.claw draft-reply --message-id demo1 --body "I'm in for Thursday!"
py -m monika.claw status <id>
```
Approved demo tasks and drafts land in `~/.monika/claw/demo_tasks.json` and `demo_drafts.json`.

## Hook it up to OpenClaw

1. Install OpenClaw and connect one chat app (Telegram is quickest) by following
   https://docs.openclaw.ai.
2. Point OpenClaw at this repo's skills folder. In `~/.openclaw/openclaw.json` add the repo's
   `skills` folder to `skills.load.extraDirs`, or copy `skills/monika-desk` into
   `<workspace>/skills/` and keep the repo two folders above it (the skill runs
   `{baseDir}/../..`). For the demo set `MONIKA_CLAW_DEMO=1` in the skill's env
   (`skills.entries.monika-desk.env`).
3. Start a new OpenClaw session (skills load per session) and ask: "What can Monika do?"
4. Real data: same Google sign-in and read-only GitHub token as `docs/desk-v1.md`. Run the
   desk app with `py -m monika.desk --pc --claw --config desk-pc.toml`.

## Demo video plan (under 2 minutes)

1. 0:00 to 0:10: split screen. Telegram on the left, Monika's desk app on the right.
2. 0:10 to 0:35: in Telegram: "Clawmas prep. What's on tomorrow, anything in my inbox I
   should answer, and remind me to buy wrapping paper by the 23rd. Alex asked about the gift
   exchange, tell them I'm in." OpenClaw runs `calendar`, `inbox`, then proposes a task and a
   draft.
3. 0:35 to 1:05: Monika's face turns to her waiting look and she reads the task preview.
   Press Approve. Then the draft preview shows with the To line. Press Not now on purpose.
4. 1:05 to 1:25: back in Telegram: "Did that go through?" OpenClaw runs `status` and says the
   task was added and the draft was declined, so nothing was saved.
5. 1:25 to 1:40: show `demo_tasks.json` with the task, and the test run (`pytest tests/test_claw.py`).

Record with mock data (`MONIKA_CLAW_DEMO=1`). Don't show real email or keys.

## Before the deadline

- [ ] OpenClaw installed, skill loaded, demo flow works end to end on your PC
- [ ] Video recorded and uploaded
- [ ] Repo link works (make sure the repo or this branch is public, or use ClawHub)
- [ ] DEV post from the submission template, in English, tag `openclawchallenge`, track set
- [ ] Post credits earlier work (the Monika desk companion) and names the model provider
