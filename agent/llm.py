"""Chat call to any OpenAI-compatible API (free tiers: Groq, Gemini, OpenRouter; or local Ollama).

Configure with env vars (they override the industry YAML's llm section):
  LLM_API_KEY    key for the provider (not needed for local Ollama)
  LLM_BASE_URL   e.g. https://api.groq.com/openai/v1
  LLM_MODEL      e.g. llama-3.3-70b-versatile
The model only reads and extracts. It never searches and its text is never used as evidence.
"""
from __future__ import annotations

import json
import math
import os
import re
import threading
import time

import requests

DEFAULT_BASE_URL = "https://api.groq.com/openai/v1"
DEFAULT_MODEL = "llama-3.3-70b-versatile"
MAX_BACKOFF_S = 60


def retry_wait(retry_after: str | None, attempt: int) -> float:
    """Free tiers rate-limit often: honour Retry-After when given, else back off exponentially. Capped."""
    try:
        if retry_after is not None and math.isfinite(float(retry_after)):
            return min(max(float(retry_after), 0.0), MAX_BACKOFF_S)
    except ValueError:
        pass
    return min(2 ** (attempt + 2), MAX_BACKOFF_S)


class LLM:
    def __init__(self, model: str | None = None, base_url: str | None = None, api_key: str | None = None,
                 json_mode: bool = True):
        self.base_url = (os.environ.get("LLM_BASE_URL") or base_url or DEFAULT_BASE_URL).rstrip("/")
        self.model = os.environ.get("LLM_MODEL") or model or DEFAULT_MODEL
        self.api_key = api_key or os.environ.get("LLM_API_KEY", "")
        local = self.base_url.startswith(("http://localhost", "http://127.0.0.1"))
        if not self.api_key and not local:
            raise SystemExit("LLM_API_KEY is not set. See README, section Setup.")
        self.json_mode = json_mode
        self.usage = {"input_tokens": 0, "output_tokens": 0, "calls": 0}
        self._lock = threading.Lock()

    def complete(self, system: str, prompt: str, max_tokens: int = 1500) -> str:
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": 0,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        }
        if self.json_mode:
            body["response_format"] = {"type": "json_object"}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        r = None
        attempts = 6
        for i in range(attempts):
            last = i == attempts - 1
            try:
                r = requests.post(f"{self.base_url}/chat/completions", json=body, headers=headers, timeout=120)
            except requests.RequestException:
                r = None
                if not last:
                    time.sleep(min(2 ** (i + 1), MAX_BACKOFF_S))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                if not last:  # no point sleeping after the final attempt
                    time.sleep(retry_wait(r.headers.get("retry-after"), i))
                continue
            break
        if r is None or r.status_code != 200:
            raise RuntimeError(f"LLM API error: {getattr(r, 'status_code', 'no response')} {getattr(r, 'text', '')[:300]}")
        data = r.json()

        u = data.get("usage") or {}
        with self._lock:
            self.usage["calls"] += 1
            self.usage["input_tokens"] += u.get("prompt_tokens", 0)
            self.usage["output_tokens"] += u.get("completion_tokens", 0)
        choices = data.get("choices") or [{}]
        return (choices[0].get("message") or {}).get("content") or ""


def parse_json(text: str) -> dict:
    """Take the last JSON object in the answer. Returns {} if none parses."""
    for m in reversed(list(re.finditer(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S))):
        try:
            return json.loads(m.group(1))
        except json.JSONDecodeError:
            continue
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            pass
    return {}
