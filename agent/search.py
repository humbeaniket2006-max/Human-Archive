"""Web search run by our own code, so every result the verifier sees was retrieved by the agent, not claimed by a model.

Provider: Tavily if TAVILY_API_KEY is set (free tier, 1000 searches a month), else DuckDuckGo (no key).
Each result: {"url", "title", "snippet"}.

Errors:
- SearchConfigError: will not fix itself (bad or missing key, missing package). The run should stop.
- SearchFailed: a query still failed after retries (rate limit, network). Skip caching that company so a rerun retries it.
"""
from __future__ import annotations

import os
import threading
import time

import requests

TAVILY_URL = "https://api.tavily.com/search"
PROVIDERS = ("tavily", "duckduckgo")


class SearchConfigError(RuntimeError):
    pass


class SearchFailed(RuntimeError):
    pass


class Searcher:
    def __init__(self, provider: str | None = None, region: str = "in-en", retries: int = 3, sleep=time.sleep):
        self.tavily_key = os.environ.get("TAVILY_API_KEY", "")
        self.provider = provider or ("tavily" if self.tavily_key else "duckduckgo")
        if self.provider not in PROVIDERS:
            raise SearchConfigError(f"search_provider must be one of {PROVIDERS}, got {self.provider!r}")
        if self.provider == "tavily" and not self.tavily_key:
            raise SearchConfigError("search_provider is tavily but TAVILY_API_KEY is not set")
        if self.provider == "duckduckgo":
            try:
                import ddgs  # noqa: F401
            except ImportError as e:
                raise SearchConfigError("DuckDuckGo search needs the ddgs package: pip install -r requirements.txt") from e
        self.region = region
        self.retries = max(1, int(retries))
        self._sleep = sleep
        self.calls = 0
        self.errors = 0
        self._lock = threading.Lock()

    def search(self, query: str, n: int = 8) -> list[dict]:
        with self._lock:
            self.calls += 1
        last_err: Exception | None = None
        for i in range(self.retries):
            try:
                rows = self._tavily(query, n) if self.provider == "tavily" else self._ddg(query, n)
                return [r for r in rows if r.get("url", "").startswith(("http://", "https://"))]
            except SearchConfigError:
                raise
            except Exception as e:  # rate limits and network errors: back off and retry
                last_err = e
                if i < self.retries - 1:
                    self._sleep(2 ** (i + 1))
        with self._lock:
            self.errors += 1
        raise SearchFailed(f"search failed after {self.retries} tries: {type(last_err).__name__}: {str(last_err)[:120]}")

    def _tavily(self, query: str, n: int) -> list[dict]:
        r = requests.post(TAVILY_URL, timeout=30, headers={"Authorization": f"Bearer {self.tavily_key}"},
                          json={"query": query, "max_results": n, "search_depth": "basic", "country": "india"})
        # bad key, plan or credit limit: retrying will not help. A 400 is about one query, so it only fails that query.
        if r.status_code in (401, 403, 432, 433):
            raise SearchConfigError(f"Tavily {r.status_code}: {r.text[:200]}")
        r.raise_for_status()
        return [{"url": x.get("url", ""), "title": x.get("title", ""), "snippet": x.get("content", "")}
                for x in r.json().get("results", [])]

    def _ddg(self, query: str, n: int) -> list[dict]:
        from ddgs import DDGS

        return [{"url": x.get("href", ""), "title": x.get("title", ""), "snippet": x.get("body", "")}
                for x in DDGS().text(query, region=self.region, max_results=n)]
