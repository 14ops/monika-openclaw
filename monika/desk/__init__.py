"""Monika desk companion v1.

A voice desk companion on the Orange Pi 5. Five jobs: today's calendar,
an inbox summary, adding a task, saving a reply draft, and a PR check.
Runs on the Claude API through monika.core.swarm.AsyncAnthropicSwarm.

Safety rules that the code enforces (not the prompt):
- There is no send tool. Drafts are saved, never sent.
- Write tools (add_task, draft_reply) only run after a yes on the next turn.
- At most 6 tool calls per ask.
- No tool spends money, deletes anything, or changes account settings.
"""
