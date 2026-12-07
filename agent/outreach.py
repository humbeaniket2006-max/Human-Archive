"""Step 3: outreach messages and sending.

Messages are built only from verified structured fields (business name from Google Places, a contact's
first name only when the two-source check verified it). Raw website text never reaches a message.
Every send goes to a test recipient that must match the one set in .env; nothing goes to a business.
"""
from __future__ import annotations

import json
import os
from datetime import date, timedelta
from pathlib import Path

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


def _fields(cfg: dict, c: Company | None) -> dict:
    task = ""
    if c:
        tasks = c.tasks.value if isinstance(c.tasks.value, list) else []
        if not tasks:
            tasks = next((st["tasks"] for st in cfg.get("sub_types", []) if st["name"] == c.sub_type), [])
        task = tasks[0] if tasks else ""
    return {"greeting": greeting(c), "company": (c.name.value if c else "") or FALLBACK_COMPANY,
            "task": task or "repair and servicing work", "sender": os.environ.get("BREVO_SENDER_NAME", "").strip() or "Human Archive team"}


def email(cfg: dict, c: Company | None = None, step: str = "opening") -> dict:
    """{"subject", "text"} for step opening, day3 or day7. Built only from structured fields."""
    o = cfg["outreach"]
    key = {"opening": "email", "day3": "followup_day3", "day7": "followup_day7"}[step]
    f = _fields(cfg, c)
    subject = o[f"{key}_subject"].format(**f)
    body = o[f"{key}_body"].format(**f).strip()
    return {"subject": subject, "text": f"{body}\n\n{o['unsubscribe_line']}"}


REQUIRED_POINTS = {"paid per recorded hour": ("paid per recorded hour", "paid for every recorded hour"),
                   "worker consent": ("each worker agrees",), "faces blurred": ("faces are blurred", "faces blurred"),
                   "who we are": ("human archive",), "visit length": ("1-2 day", "1 to 2 days"), "ask": ("call",)}


def check_message(text: str, kind: str, limit: int = 300) -> list[str]:
    """Problems with an opening message; [] when it passes."""
    issues, low = [], text.lower()
    if "\u2014" in text or "\u2013" in text:
        issues.append("contains an em or en dash")
    for point, phrases in REQUIRED_POINTS.items():
        if not any(p in low for p in phrases):
            issues.append(f"missing: {point}")
    if kind == "linkedin" and len(text) > limit:
        issues.append(f"{len(text)} characters, over {limit}")
    if kind == "email":
        body = text.split("\n\n")[1:2]
        n = len([ln for ln in (body[0] if body else "").splitlines() if ln.strip()])
        if not 4 <= n <= 6:
            issues.append(f"email body has {n} lines, expected about 5")
    if "{" in text or "}" in text:
        issues.append("unfilled template field")
    return issues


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


STEP_ORDER = ("day3", "day7")


def load_state(run_dir: Path) -> dict:
    path = Path(run_dir) / "outreach_state.json"
    return json.loads(path.read_text()) if path.exists() else {}


def save_state(run_dir: Path, state: dict) -> None:
    (Path(run_dir) / "outreach_state.json").write_text(json.dumps(state, indent=2, ensure_ascii=False))


def entry_for(state: dict, c: Company) -> dict:
    return state.setdefault(c.key, {"company": c.name.value, "steps": [], "schedule": {}, "stopped": ""})


def record(run_dir, c: Company, step: str, recipient: str, result: dict, today: date | None = None,
           followup_days=(3, 7)) -> dict:
    """Append a sent step to <run>/outreach_state.json. The opening email starts the day 3 / day 7 schedule."""
    state = load_state(run_dir)
    e = entry_for(state, c)
    e["steps"].append({"step": step, "to": recipient, "at": now(), **result})
    if step == "email_opening" and not e["schedule"]:
        d0 = today or date.today()
        e["started"] = d0.isoformat()
        e["schedule"] = {f"day{n}": (d0 + timedelta(days=n)).isoformat() for n in followup_days}
    save_state(run_dir, state)
    return e


def sent_steps(e: dict) -> set[str]:
    return {x["step"] for x in e.get("steps", [])}


def due_step(e: dict, today: date) -> str:
    """The next follow-up due on or before today, or '' (stopped, finished, or nothing due)."""
    if e.get("stopped") or "email_opening" not in sent_steps(e):
        return ""
    for step in STEP_ORDER:
        when = e.get("schedule", {}).get(step)
        if when and f"email_{step}" not in sent_steps(e):
            return step if date.fromisoformat(when) <= today else ""
    return ""


def opening_message_id(e: dict) -> str:
    return next((x.get("message_id", "") for x in e.get("steps", []) if x["step"] == "email_opening"), "")


def mark_replied(run_dir, company: str, when: str | None = None) -> str:
    """Stop a sequence by hand when a reply comes in. Matches company name (case-insensitive) or key."""
    state = load_state(run_dir)
    want = company.strip().lower()
    hits = [k for k, e in state.items() if k.lower() == want or e.get("company", "").strip().lower() == want]
    if not hits:
        names = ", ".join(e.get("company", k) for k, e in state.items()) or "none"
        raise SystemExit(f"No outreach found for {company!r}. Companies with outreach: {names}")
    for k in hits:
        state[k]["stopped"] = f"replied (marked by hand {when or now()})"
    save_state(run_dir, state)
    return hits[0]


def followups(run_dir, cfg: dict, companies: dict, today: date, email_to: str, brevo=None, dry_run: bool = True,
              log=print) -> list[dict]:
    """Send what is due today. Checks Brevo events first: a bounce or unsubscribe stops the sequence.
    companies: {key: Company}. Returns the actions taken (or that would be taken in a dry run)."""
    state = load_state(run_dir)
    actions = []
    for key, e in state.items():
        if e.get("stopped"):
            log(f"  {e['company']}: stopped ({e['stopped']}), nothing to send")
            continue
        mid = opening_message_id(e)
        if brevo and mid:
            ev = brevo.stop_event(mid)
            if ev:
                e["stopped"] = f"brevo event: {ev}"
                log(f"  {e['company']}: stopped ({e['stopped']})")
                continue
        step = due_step(e, today)
        if not step:
            nxt = next((f"{s} on {e['schedule'][s]}" for s in STEP_ORDER
                        if s in e.get("schedule", {}) and f"email_{s}" not in sent_steps(e)), "sequence finished")
            log(f"  {e['company']}: nothing due ({nxt})")
            continue
        msg = email(cfg, companies.get(key), step)
        action = {"company": e["company"], "step": f"email_{step}", "to": email_to, "subject": msg["subject"]}
        if dry_run:
            log(f"  {e['company']}: WOULD SEND {step} to {email_to}: {msg['subject']}")
        else:
            new_id = brevo.send(email_to, msg["subject"], msg["text"], in_reply_to=mid)
            e["steps"].append({"step": f"email_{step}", "to": email_to, "at": now(), "message_id": new_id})
            action["message_id"] = new_id
            log(f"  {e['company']}: sent {step} to {email_to}, message id {new_id}")
        actions.append(action)
    if not dry_run or any(e.get("stopped", "").startswith("brevo") for e in state.values()):
        save_state(run_dir, state)
    return actions
