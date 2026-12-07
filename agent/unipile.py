"""LinkedIn through the Unipile API v2 (https://developer.unipile.com/v2.0).

  Auth:   X-API-KEY: <UNIPILE_API_KEY>
  Base:   UNIPILE_BASE_URL (default https://api.unipile.com/v2); account routes are {base}/{UNIPILE_ACCOUNT_ID}/...
  Lookup: GET  {base}/{acc}/users/{public_identifier}?variant=linkedin_classic  -> id
  Invite: POST {base}/{acc}/users/me/relation-requests  {"user_id", "message"}
  DM:     POST {base}/{acc}/inboxes/CLASSIC_PRIMARY/chats/send  {"users_ids", "text"}

LinkedIn caps invitation notes at 300 characters (paid) or 200 (free). Unipile recommends at most
1 invitation every 10 seconds and 50 a day. Automating LinkedIn is against its terms: keep volume tiny.
"""
from __future__ import annotations

import os
import re
import time
from urllib.parse import unquote, urlparse

import requests

DEFAULT_BASE_URL = "https://api.unipile.com/v2"
NOTE_LIMIT_PAID = 300
NOTE_LIMIT_FREE = 200


class UnipileError(RuntimeError):
    def __init__(self, status: int, error_type: str, detail: str):
        super().__init__(f"Unipile {status} {error_type}: {detail}")
        self.status, self.error_type = status, error_type


class InviteLimitReached(UnipileError):
    """LinkedIn's invitation limit (422 cannot_resend_yet): stop inviting from this account for now."""


def public_identifier(profile: str) -> str:
    """'https://www.linkedin.com/in/jane-doe-123/?x=1' or 'jane-doe-123' -> 'jane-doe-123'."""
    p = (profile or "").strip()
    if "linkedin.com" in p:
        parts = [x for x in urlparse(p if "://" in p else "https://" + p).path.split("/") if x]
        if len(parts) >= 2 and parts[0] == "in":
            return unquote(parts[1])
        raise ValueError(f"not a LinkedIn profile URL (expected linkedin.com/in/<name>): {profile!r}")
    if not re.fullmatch(r"[A-Za-z0-9_%.\-]{2,100}", p):
        raise ValueError(f"not a LinkedIn profile URL or public identifier: {profile!r}")
    return p


class Unipile:
    def __init__(self, api_key: str | None = None, account_id: str | None = None, base_url: str | None = None,
                 session=None, sleep=time.sleep):
        self.api_key = api_key or os.environ.get("UNIPILE_API_KEY", "")
        self.account_id = account_id or os.environ.get("UNIPILE_ACCOUNT_ID", "")
        self.base_url = (base_url or os.environ.get("UNIPILE_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        missing = [k for k, v in (("UNIPILE_API_KEY", self.api_key), ("UNIPILE_ACCOUNT_ID", self.account_id)) if not v]
        if missing:
            raise SystemExit(f"{', '.join(missing)} not set. See README, section Setup.")
        if not re.fullmatch(r"acc_[A-Za-z0-9_\-]+", self.account_id):
            raise SystemExit("UNIPILE_ACCOUNT_ID should look like acc_... (Unipile dashboard, Accounts).")
        self.http = session or requests
        self._sleep = sleep
        self.calls = 0

    def _url(self, path: str) -> str:
        return f"{self.base_url}/{self.account_id}/{path.lstrip('/')}"

    def _request(self, method: str, path: str, **kw) -> dict:
        headers = {"X-API-KEY": self.api_key, "accept": "application/json"}
        r = None
        for attempt in range(3):
            r = self.http.request(method, self._url(path), headers=headers, timeout=30, **kw)
            self.calls += 1
            if r.status_code == 429 and attempt < 2:  # Unipile's own rate limit: wait as told, then retry
                wait = r.headers.get("retry-after", "")
                self._sleep(min(float(wait), 60) if wait.replace(".", "", 1).isdigit() else 10)
                continue
            break
        if 200 <= r.status_code < 300:
            return r.json() if r.content else {}
        try:
            body = r.json()
        except ValueError:
            body = {}
        etype = str(body.get("type") or body.get("error") or "")
        detail = str(body.get("detail") or body.get("title") or body.get("message") or r.text)[:300]
        cls = InviteLimitReached if r.status_code == 422 and "cannot_resend_yet" in etype + detail else UnipileError
        raise cls(r.status_code, etype, detail)

    def resolve_user(self, profile: str) -> dict:
        """Profile URL or public identifier -> {"id", "public_identifier", "display_name"}."""
        slug = public_identifier(profile)
        d = self._request("GET", f"users/{slug}", params={"variant": "linkedin_classic"})
        if not d.get("id"):
            raise UnipileError(200, "no_id", f"profile lookup for {slug!r} returned no id")
        return {"id": d["id"], "public_identifier": d.get("public_identifier", slug), "display_name": d.get("display_name", "")}

    def send_invitation(self, user_id: str, note: str, note_limit: int = NOTE_LIMIT_PAID) -> dict:
        if len(note) > note_limit:
            raise ValueError(f"invitation note is {len(note)} characters; the limit is {note_limit}")
        d = self._request("POST", "users/me/relation-requests", json={"user_id": user_id, "message": note})
        return {"invitation_id": d.get("id", ""), "type": d.get("type", "")}

    def send_message(self, user_id: str, text: str) -> dict:
        d = self._request("POST", "inboxes/CLASSIC_PRIMARY/chats/send", json={"users_ids": user_id, "text": text})
        return {"chat_id": d.get("chat_id", ""), "message_id": d.get("message_id", "")}
