"""Offline tests for agent/search.py: errors that will not fix themselves stop at once; transient ones retry, then raise."""
import pytest

import agent.search as sm
from agent.search import SearchConfigError, Searcher, SearchFailed


class Resp:
    def __init__(self, code, body=None):
        self.status_code, self._body, self.text = code, body or {}, "msg"

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def tavily(monkeypatch, *replies):
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    queue = list(replies)
    calls = []

    def post(*a, **k):
        calls.append(k)
        return queue.pop(0)

    monkeypatch.setattr(sm.requests, "post", post)
    sleeps = []
    return Searcher(sleep=sleeps.append), calls, sleeps


def test_tavily_results_parsed(monkeypatch):
    s, calls, _ = tavily(monkeypatch, Resp(200, {"results": [
        {"url": "https://a.example/x", "title": "A", "content": "snip"}, {"url": "javascript:alert(1)", "title": "bad"}]}))
    assert s.provider == "tavily"
    assert s.search("q") == [{"url": "https://a.example/x", "title": "A", "snippet": "snip"}]
    assert calls[0]["headers"]["Authorization"] == "Bearer tvly-test"


def test_bad_key_stops_at_once_without_sleeping(monkeypatch):
    s, calls, sleeps = tavily(monkeypatch, Resp(401))
    with pytest.raises(SearchConfigError):
        s.search("q")
    assert len(calls) == 1 and sleeps == []


def test_transient_error_retries_then_raises(monkeypatch):
    s, calls, sleeps = tavily(monkeypatch, Resp(503), Resp(503), Resp(503))
    with pytest.raises(SearchFailed):
        s.search("q")
    assert len(calls) == 3 and sleeps == [2, 4] and s.errors == 1


def test_transient_error_then_success(monkeypatch):
    s, _, _ = tavily(monkeypatch, Resp(429), Resp(200, {"results": [{"url": "https://ok.example", "title": "t", "content": ""}]}))
    assert s.search("q")[0]["url"] == "https://ok.example"


def test_tavily_without_key_is_a_config_error(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    with pytest.raises(SearchConfigError):
        Searcher("tavily")
    with pytest.raises(SearchConfigError):
        Searcher("bing")


def test_missing_ddgs_package_is_a_config_error(monkeypatch):
    import builtins

    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    real_import = builtins.__import__

    def no_ddgs(name, *a, **k):
        if name == "ddgs":
            raise ImportError("no ddgs")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_ddgs)
    with pytest.raises(SearchConfigError):
        Searcher()
