"""Monika x OpenClaw: OpenClaw does the legwork, Monika's desk asks Seth before anything changes.

    python -m monika.claw calendar            read today's calendar
    python -m monika.claw add-task --title X  propose a task (waits for Approve on Monika's desk)
    python -m monika.desk --pc --claw         Monika's desk app with OpenClaw approvals

OpenClaw runs these commands through the monika-desk skill (skills/monika-desk/SKILL.md).
Reads answer right away. Writes only become proposals. There is no approve command:
the only way a proposal runs is Seth pressing Approve (or typing yes) in Monika's desk app.
"""
