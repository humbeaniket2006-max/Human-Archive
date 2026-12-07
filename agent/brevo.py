"""Email through Brevo's transactional API.

  Send:   POST https://api.brevo.com/v3/smtp/email                    (header api-key)
  Events: GET  https://api.brevo.com/v3/smtp/statistics/events?messageId=...

Sender: BREVO_SENDER_EMAIL (verified in Brevo) and BREVO_SENDER_NAME. Replies go to REPLY_TO_EMAIL.
Follow-ups reply in the same thread (In-Reply-To / References).
"""
from __future__ import annotations

import os

import requests

API = "https://api.brevo.com/v3"
# Events that end a sequence: the address bounced or was rejected, or the person opted out.
STOP_EVENTS = ("hardbounces", "softbounces", "bounces", "blocked", "invalid", "spam", "unsubscribed")


class BrevoError(RuntimeError):
    pass


class Brevo:
    def __init__(self, api_key: str | None = None, session=None):
        self.api_key = api_key or os.environ.get("BREVO_API_KEY", "")
        self.sender_email = os.environ.get("BREVO_SENDER_EMAIL", "").strip()
        self.sender_name = os.environ.get("BREVO_SENDER_NAME", "").strip() or "Human Archive"
        self.reply_to = os.environ.get("REPLY_TO_EMAIL", "").strip()
        missing = [k for k, v in (("BREVO_API_KEY", self.api_key), ("BREVO_SENDER_EMAIL", self.sender_email),
                                  ("REPLY_TO_EMAIL", self.reply_to)) if not v]
        if missing:
            raise SystemExit(f"{', '.join(missing)} not set. See README, section Setup.")
        self.http = session or requests
        self.calls = 0

    def _headers(self) -> dict:
        return {"api-key": self.api_key, "accept": "application/json", "content-type": "application/json"}

    def send(self, to: str, subject: str, text: str, in_reply_to: str = "") -> str:
        """Send a plain-text email. Returns Brevo's messageId."""
        body = {
            "sender": {"name": self.sender_name, "email": self.sender_email},
            "to": [{"email": to}],
            "replyTo": {"email": self.reply_to},
            "subject": subject,
            "textContent": text,
            "headers": {"List-Unsubscribe": f"<mailto:{self.reply_to}?subject=unsubscribe>"},
        }
        if in_reply_to:
            body["headers"].update({"In-Reply-To": in_reply_to, "References": in_reply_to})
        r = self.http.request("POST", f"{API}/smtp/email", headers=self._headers(), json=body, timeout=30)
        self.calls += 1
        if r.status_code not in (200, 201, 202):
            raise BrevoError(f"Brevo send {r.status_code}: {r.text[:300]}")
        mid = (r.json() or {}).get("messageId", "")
        if not mid:
            raise BrevoError("Brevo accepted the email but returned no messageId")
        return mid

    def stop_event(self, message_id: str) -> str:
        """The first event that should stop follow-ups for this message ('' if none)."""
        r = self.http.request("GET", f"{API}/smtp/statistics/events", headers=self._headers(),
                              params={"messageId": message_id, "limit": 100}, timeout=30)
        self.calls += 1
        if r.status_code != 200:
            raise BrevoError(f"Brevo events {r.status_code}: {r.text[:300]}")
        for e in (r.json() or {}).get("events", []):
            name = str(e.get("event", "")).lower()
            if name in STOP_EVENTS:
                return name
        return ""
