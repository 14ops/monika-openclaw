# Tracing Monika with Sentry Agent Tracing

Monika records a span for every ask, model call and tool call. With
`--sentry`, each one also goes to Sentry as a `gen_ai` span, so Sentry's
Agents view shows Monika's runs, token use, tool calls and tool errors.

## What a trace looks like

One ask is one trace:

```
invoke_agent monika_desk          monika.ask.stop = pending, tool_calls = 2
├── chat qwen3.5:9b               tokens in/out, finish_reasons = tool_calls
├── execute_tool inbox_summary
├── chat qwen3.5:9b
└── execute_tool draft_reply      monika.write_preview = true (nothing changed)

invoke_agent monika_desk          monika.ask.stop = confirmed   (Seth said yes)
└── execute_tool draft_reply      monika.write_approved = true
```

Writes are split on purpose. The model can only ask for a write. Monika runs
its preview and stops. The real write runs on the next turn, after a yes, in a
trace of its own. So "did the agent change anything without asking?" has a
yes/no answer in Sentry: every `monika.write_approved = true` span comes from
a turn with no model call in it.

Attributes on Monika's spans:

| Attribute | On | Meaning |
|---|---|---|
| `gen_ai.usage.input_tokens`, `output_tokens`, `total_tokens` | chat, invoke_agent | tokens per call, and totals per ask |
| `gen_ai.response.finish_reasons` | chat | `tool_calls`, `stop`, `length` (Ollama) or `tool_use`, `end_turn` (Claude) |
| `gen_ai.tool.name` | execute_tool | which desk tool |
| `error.type` | any | exception name when a tool or model call failed |
| `monika.ask.stop` | invoke_agent | `end`, `pending`, `confirmed`, `cancelled`, `cap`, `max_tokens`, `refusal` |
| `monika.ask.tool_calls` | invoke_agent | tool calls in the ask (cap is 6) |
| `monika.ask.pending_write` | invoke_agent | the write waiting for a yes |
| `monika.write_preview`, `monika.write_approved` | execute_tool | preview only, or the real write after a yes |

## Privacy

Tool arguments and results hold calendar titles and email subjects, so they
are not sent by default. Turn them on with `MONIKA_SENTRY_CONTENT=1` or
`trace_run --content`. The trace run uses made-up demo data, so `--content`
is safe there. Prompts and replies are never sent.

## Setup

1. Make a free Sentry account and a Python project. The free Developer plan
   includes Agent Tracing for one user.
2. Copy the project's DSN.
3. Install:

   ```
   pip install -e ".[sentry]"
   ```

4. Run a local model with Ollama (no paid key):

   ```
   ollama pull qwen3.5:9b
   ```

5. Send a trace run (demo data, nothing of yours is read):

   Windows PowerShell:

   ```
   $env:SENTRY_DSN = "https://...your DSN..."
   py -m monika.desk.trace_run --model qwen3.5:9b --content
   ```

   macOS or Linux:

   ```
   export SENTRY_DSN="https://...your DSN..."
   python -m monika.desk.trace_run --model qwen3.5:9b --content
   ```

   No model at all? `--backend scripted` sends the same seven asks with canned
   model replies. Use it to check the wiring, not for the write-up.

6. Open Sentry, then Insights > AI > Agents (or Explore > Traces and filter on
   `span.op:gen_ai.invoke_agent`).

To trace the real desk app instead of the demo run:

```
python -m monika.desk --text --backend ollama --sentry
python -m monika.desk --pc --backend ollama --sentry
```

## What to look for in the traces

- Model calls per ask. A good ask is one or two `chat` spans. More means the
  model looped on tools.
- `finish_reasons = length` on a chat span: the reply was cut off.
- `error.type` on an `execute_tool` span. `BadToolArguments` means the model
  sent arguments that weren't valid JSON, which small local models do.
- `monika.ask.stop = cap`: the model hit the 6 tool call limit.
- Input tokens growing ask by ask: the conversation history is getting long.
- Time spent in `chat` versus `execute_tool`: the model is usually the slow part
  on a local GPU.
