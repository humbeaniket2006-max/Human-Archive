"""Step 3: outreach messages and sending.

Messages are built only from verified structured fields (business name from Google Places, a contact's
first name only when the two-source check verified it). Raw website text never reaches a message.
Every send goes to a test recipient that must match the one set in .env; nothing goes to a business.
"""
from __future__ import annotations

import json
import os

from .schema import Company, now

FALLBACK_COMPANY = "your team"


class RecipientRefused(SystemExit):
    pass


def greeting(c: Company | None) -> str:
    v = (c.contact.value or {}) if c else {}
    name = v.get("name", "") if c and c.contact.verified else ""
    first = name.split()[0] if isinstance(name, str) and name.split() else ""
    return first or "there"


def linkedin_note(cfg: dict, c: Company | None = None) -> str:
    """Connection note within LinkedIn's limit. Uses the short template when the limit is 200."""
    o = cfg.get("outreach", {})
    limit = int(o.get("linkedin_note_limit", 300))
    template = o["linkedin_note"] if limit >= 300 else o["linkedin_note_short"]
    company = (c.name.value if c else "") or FALLBACK_COMPANY
    for comp in (company, FALLBACK_COMPANY):
        note = " ".join(template.format(greeting=greeting(c), company=comp).split())
        if len(note) <= limit:
            return note
    raise ValueError(f"linkedin note template is over {limit} characters even without the company name")


def check_test_recipient(given: str, env_key: str) -> str:
    """Refuse to send unless --test-recipient is given and equals the test recipient set in .env."""
    allowed = os.environ.get(env_key, "").strip()
    given = (given or "").strip()
    if not given:
        raise RecipientRefused("Refusing to send: --test-recipient is required. Sends never go to a business.")
    if not allowed:
        raise RecipientRefused(f"Refusing to send: set {env_key} in .env to your own test recipient first.")
    if given.rstrip("/").lower() != allowed.rstrip("/").lower():
        raise RecipientRefused(f"Refusing to send: --test-recipient does not match {env_key} in .env.")
    return allowed


def record(run_dir, c: Company, step: str, recipient: str, result: dict) -> None:
    """Append a sent step to <run>/outreach_state.json, keyed by company."""
    path = run_dir / "outreach_state.json"
    state = json.loads(path.read_text()) if path.exists() else {}
    entry = state.setdefault(c.key, {"company": c.name.value, "steps": [], "stopped": ""})
    entry["steps"].append({"step": step, "to": recipient, "at": now(), **result})
    path.write_text(json.dumps(state, indent=2, ensure_ascii=False))
