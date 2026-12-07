"""Web search run by our own code, so every result the verifier sees was retrieved by the agent, not claimed by a model.

Provider: Tavily if TAVILY_API_KEY is set (free tier, 1000 searches a month), else DuckDuckGo (no key).
Each result: {"url", "title", "snippet"}.
"""
from __future__ import annotations

import os
import threading
import time

import requests

TAVILY_URL = "https://api.tavily.com/search"


class Searcher:
    def __init__(self, provider: str | None = None, region: str = "in-en"):
        self.tavily_key = os.environ.get("TAVILY_API_KEY", "")
        self.provider = provider or ("tavily" if self.tavily_key else "duckduckgo")
        self.region = region
        self.calls = 0
        self.errors = 0
        self._lock = threading.Lock()

    def search(self, query: str, n: int = 8) -> list[dict]:
        with self._lock:
            self.calls += 1
        for i in range(3):
            try:
                rows = self._tavily(query, n) if self.provider == "tavily" else self._ddg(query, n)
                return [r for r in rows if r.get("url", "").startswith(("http://", "https://"))]
            except Exception:  # rate limits and network errors: back off, then give up on this query only
                time.sleep(2 ** (i + 1))
        with self._lock:
            self.errors += 1
        return []

    def _tavily(self, query: str, n: int) -> list[dict]:
        r = requests.post(TAVILY_URL, timeout=30, headers={"Authorization": f"Bearer {self.tavily_key}"},
                          json={"query": query, "max_results": n, "search_depth": "basic", "country": "india"})
        r.raise_for_status()
        return [{"url": x.get("url", ""), "title": x.get("title", ""), "snippet": x.get("content", "")}
                for x in r.json().get("results", [])]

    def _ddg(self, query: str, n: int) -> list[dict]:
        from ddgs import DDGS

        return [{"url": x.get("href", ""), "title": x.get("title", ""), "snippet": x.get("body", "")}
                for x in DDGS().text(query, region=self.region, max_results=n)]
