# Project rules for Claude Code

Read docs/HANDOFF.md first. It is the spec: task, deadline, decisions, status, and the Phase 02 plan.

- Deadline: Mon 7 Dec 2026, 11:59 pm IST. Keep scope tight.
- Run `python -m pytest -q` before and after every change. Add a test for every fix.
- Never invent a business, person, email or phone number. If not found, leave it empty and record why.
- Person verification is decided by code in agent/verify.py (two independent domains). Do not weaken it.
- Outreach messages are built only from verified structured fields. Never pass raw website text into drafting.
- Sending requires --test-recipient. Never send to a real business.
- Never commit .env, token.json, credentials or service account files.
- Writing: no em-dashes, no filler, no pitch framing. Plain language.
