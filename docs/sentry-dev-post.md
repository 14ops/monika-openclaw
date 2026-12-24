---
title: I traced my desk companion's local-model agent with Sentry, and caught it asking twice
published: false
tags: devchallenge, sentrychallenge, ai, python
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02).*

<!-- Before posting: fill every [BRACKET], rewrite the title around your real finding, add screenshots. -->

## What I Built

Monika is my desk companion. She reads my calendar, my inbox senders and subjects, and my GitHub PR checks. She can also add a Google Task or save a Gmail reply draft, but only after I say yes. The model can ask for a change. It can't make one.

For this challenge I moved Monika's tool loop onto a local open-weight model (qwen3.5:9b on Ollama, no paid key) and traced every step with Sentry Agent Tracing. I wanted two answers:

- Where does the time and the token budget go on a 9B model running on my own GPU?
- Can I prove from the traces that nothing changed without my yes?

## Demo

[VIDEO LINK: screen recording of the trace run in the terminal, then the same run in Sentry's Agents view]

## Code

https://github.com/14ops/monika-openclaw

- `monika/core/local_swarm.py`: the desk tool loop on any OpenAI-compatible server (Ollama here)
- `monika/core/sentry_tracing.py`: turns Monika's spans into Sentry `gen_ai` spans
- `monika/desk/trace_run.py`: seven scripted asks on demo data, so anyone can reproduce the traces

## How I Traced My Agent with Sentry

Monika already recorded her own spans for a terminal summary. I added a `SentryTracer` that opens a matching Sentry span for each one, using the Python SDK's manual agent instrumentation:

| Monika span | Sentry op | Name in Sentry |
|---|---|---|
| one ask | `gen_ai.invoke_agent` | `invoke_agent monika_desk` |
| model call | `gen_ai.chat` | `chat qwen3.5:9b` |
| read tool | `gen_ai.execute_tool` | `execute_tool calendar_today` |
| write preview | `gen_ai.execute_tool` | `execute_tool add_task` + `monika.write_preview=true` |
| approved write | `gen_ai.execute_tool` | `execute_tool add_task` + `monika.write_approved=true` |

Each chat span carries `gen_ai.usage.input_tokens`, `output_tokens` and `finish_reasons`. Each ask carries how it ended (`monika.ask.stop`: end, pending, confirmed, cancelled, cap) and how many tools it used. A failed tool sets the span status to error and `error.type`.

```python
tracer = SentryTracer(provider="ollama", record_content=False)
swarm = AsyncLocalDeskSwarm(base_url="http://localhost:11434/v1", tracer=tracer)
```

The write split shows up as its own trace. The ask that wants a change ends at `pending` with a preview span. My "yes" is a second trace with no model call in it, just the approved write. So the question "did the agent change anything on its own?" becomes a Sentry query: every `monika.write_approved:true` span sits in a trace with zero `gen_ai.chat` spans.

Privacy: tool arguments and results hold my calendar titles and email subjects, so they stay on my machine unless I turn on `MONIKA_SENTRY_CONTENT=1`. The trace run uses made-up demo data, so I turned it on there.

## What the Traces Showed

<!-- Write this from your real run. Look for the things in docs/sentry-agent-tracing.md ("What to look for"). Delete the prompts below. -->

**Performance.** [How long one ask takes on your GPU. How much of it is `chat` versus `execute_tool`. Tokens per ask, and how input tokens grow as the history gets longer.]

**What went wrong.** [The real problem you found. For example: a chat span with `finish_reasons=length`, a `BadToolArguments` error from the 9B model, an ask that looped on the same tool, or an ask that hit `monika.ask.stop=cap`.]

**How I fixed it.** [What you changed, and the before and after trace.]

## Traces and Screenshots

[SCREENSHOT: Agents view with the seven asks]

[SCREENSHOT: one ask's trace waterfall: invoke_agent > chat > execute_tool]

[SCREENSHOT: the pending ask next to the confirmed ask, showing write_preview and write_approved]

[SCREENSHOT: the span that showed the problem, with its attributes]

## Bonus

Monika runs on qwen3.5:9b through Ollama: an open-weight model on my own GPU, no API key. The desk companion itself was built earlier this month. The local-model loop, the Sentry tracing and the trace run are new for this challenge, and I built them with help from Claude, an AI coding agent.
