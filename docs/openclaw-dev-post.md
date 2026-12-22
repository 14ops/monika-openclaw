<!-- Draft for the DEV submission. Not posted. Paste into the template at
https://dev.to/challenges/openclaw-2026-12-16, fill the links, and check every line first. -->

---
title: Monika: OpenClaw does my Clawmas errands, my desk companion asks before anything changes
tags: openclawchallenge, devchallenge, ai, python
---

*This is a submission for the [OpenClaw Challenge: Round 2](https://dev.to/challenges/openclaw-2026-12-16).*

## What it does

December is busy. Gift exchanges, holiday shoots, family dinners, plus PRs that still need
checking. I wanted an agent that does the running around for me, without letting it change my
stuff behind my back.

Monika is my desk companion. With the `monika-desk` skill, I text OpenClaw "Clawmas prep" and
it reads my calendar, my inbox senders and subjects, and my PR checks, then plans the job.
When the job needs a change, like a Google Task or a Gmail reply draft, OpenClaw can only
propose it. Monika's face on my desk lights up, reads the preview, and shows Approve and Not
now. Nothing changes until I press Approve.

## How it works

- OpenClaw runs the skill's commands (`python -m monika.claw calendar`, `inbox`, `prs`,
  `add-task`, `draft-reply`, `status`).
- Reads answer right away. Changes become proposals in a local queue.
- Monika's desk app picks up each proposal, rebuilds the preview from its arguments, and runs
  exactly those arguments only when I press Approve. There is no approve command for the agent.
- OpenClaw checks `status` and tells me what happened.
- Drafts are never sent. Proposals expire after 15 minutes.

Try it with demo data, no keys:
```
py -m monika.desk --pc --demo --claw
set MONIKA_CLAW_DEMO=1
py -m monika.claw add-task --title "Buy wrapping paper" --due 2026-12-23
```

## Demo

<!-- YouTube link -->

## Track

All I Want for Clawmas. It handles personal holiday errands (gift exchange replies, wrapping
paper reminders, checking the day) and saves me the app switching, while keeping me in charge
of every change.

## Setup

Repo: <!-- public repo link or ClawHub skill -->. Setup steps are in
`docs/openclaw-challenge.md`.

## Disclosures

- Model provider: <!-- the model you run OpenClaw with -->.
- Pre-existing work: the Monika desk companion (calendar, inbox, task and draft tools, and the
  PC desktop app) was built earlier this month in the same repo. The OpenClaw skill, the
  command line, the approval queue and the desk app's OpenClaw approvals are new for this
  challenge.
- No paid service is required for the demo. Real mode uses my own Google sign-in and a
  read-only GitHub token.
