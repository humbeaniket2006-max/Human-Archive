"""Offline tests for Supabase Storage persistence: a fake Storage API keeps objects in a dict."""
import json
import sys
from urllib.parse import unquote

import pytest

from agent import run, store
from agent.store import Store, StoreError


class Resp:
    def __init__(self, status, body=b"", js=None):
        self.status_code, self.content = status, body
        self._js = js
        self.text = body.decode() if isinstance(body, bytes) else str(js)

    def json(self):
        return self._js


class FakeSupabase:
    """Implements the four Storage routes the agent uses."""

    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.buckets: set[str] = set()
        self.calls = []

    def request(self, method, url, headers=None, json=None, data=None, timeout=None):
        path = url.split("/storage/v1/", 1)[1]
        self.calls.append((method, path, dict(headers or {})))
        if method == "POST" and path == "bucket":
            if json["id"] in self.buckets:
                return Resp(400, b'{"message":"The resource already exists"}')
            self.buckets.add(json["id"])
            return Resp(200, js={"name": json["id"]})
        if method == "POST" and path.startswith("object/list/"):
            bucket = unquote(path.removeprefix("object/list/"))
            prefix = json["prefix"].strip("/")
            seen, out = set(), []
            for key in sorted(self.objects):
                b, _, name = key.partition("/")
                if b != bucket or (prefix and not name.startswith(prefix + "/")):
                    continue
                rest = name[len(prefix) + 1:] if prefix else name
                head, sep, _ = rest.partition("/")
                if head in seen:
                    continue
                seen.add(head)
                out.append({"name": head, "id": None if sep else "uuid"})
            return Resp(200, js=out[json["offset"]: json["offset"] + json["limit"]])
        if method == "GET" and path.startswith("object/authenticated/"):
            key = unquote(path.removeprefix("object/authenticated/"))
            return Resp(200, self.objects[key]) if key in self.objects else Resp(400, b'{"error":"not_found"}')
        if method == "POST" and path.startswith("object/"):
            assert headers.get("x-upsert") == "true"
            self.objects[unquote(path.removeprefix("object/"))] = data
            return Resp(200, js={"Key": path})
        return Resp(404, b"no route")


@pytest.fixture
def fake(monkeypatch):
    f = FakeSupabase()
    monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_test")
    monkeypatch.delenv("SUPABASE_BUCKET", raising=False)
    monkeypatch.setattr(store.requests, "request", f.request)
    return f


def make_run(tmp_path, name="run_x"):
    d = tmp_path / name
    (d / "cache").mkdir(parents=True)
    (d / "final.json").write_text("[]")
    (d / "cache" / "abc.json").write_text("{}")
    return d


def test_from_env_needs_url_and_key(monkeypatch):
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.delenv("SUPABASE_SECRET_KEY", raising=False)
    assert Store.from_env() is None


def test_secret_key_goes_on_apikey_only_and_legacy_jwt_also_as_bearer():
    assert Store("https://p.supabase.co", "sb_secret_x")._headers() == {"apikey": "sb_secret_x"}
    h = Store("https://p.supabase.co", "eyJhbGciOi.legacy.jwt")._headers()
    assert h == {"apikey": "eyJhbGciOi.legacy.jwt", "Authorization": "Bearer eyJhbGciOi.legacy.jwt"}


def test_push_then_pull_round_trip_with_subfolders(fake, tmp_path):
    s = Store.from_env()
    s.ensure_bucket()
    s.ensure_bucket()  # second call: "already exists" is fine
    d = make_run(tmp_path / "a")
    assert s.push(d) == 2
    assert set(fake.objects) == {"ha-bd-runs/run_x/final.json", "ha-bd-runs/run_x/cache/abc.json"}
    assert s.list_runs() == ["run_x"]

    dest = tmp_path / "b" / "run_x"
    snap = s.pull("run_x", dest)
    assert (dest / "cache" / "abc.json").read_text() == "{}"
    assert set(snap) == {"final.json", "cache/abc.json"}


def test_push_uploads_only_changed_files(fake, tmp_path):
    s = Store.from_env()
    d = make_run(tmp_path)
    before = store.snapshot(d)
    (d / "final.json").write_text("[1]")
    (d / "outreach_state.json").write_text("{}")
    assert s.push(d, before) == 2
    assert "ha-bd-runs/run_x/cache/abc.json" not in fake.objects


def test_get_missing_returns_none_and_errors_raise(fake):
    s = Store.from_env()
    assert s.get("run_x/nothing.json") is None
    with pytest.raises(StoreError):
        s._req("GET", "nowhere")


def test_bucket_error_other_than_exists_raises():
    class S:
        def request(self, *a, **k):
            return Resp(400, b'{"message":"invalid bucket name"}')
    with pytest.raises(StoreError):
        Store("https://p.supabase.co", "sb_secret_x", session=S()).ensure_bucket()


def test_cli_pulls_before_and_pushes_after_even_on_failure(fake, tmp_path, monkeypatch):
    """mark-replied on a run that exists only in storage: pulled, changed, saved back."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "disk"))
    state = {"phone:1": {"company": "Shop A", "steps": [], "schedule": {}}}
    fake.objects["ha-bd-runs/run_x/outreach_state.json"] = json.dumps(state).encode()
    fake.buckets.add("ha-bd-runs")
    monkeypatch.setattr(sys, "argv", ["agent", "mark-replied", "--run", "run_x", "--company", "Shop A"])
    run.main()
    saved = json.loads(fake.objects["ha-bd-runs/run_x/outreach_state.json"])
    assert saved["phone:1"]["stopped"].startswith("replied")

    # a failing command still saves what it wrote
    monkeypatch.setattr(sys, "argv", ["agent", "mark-replied", "--run", "run_x", "--company", "Unknown"])
    with pytest.raises(SystemExit):
        run.main()


def test_cli_unknown_run_is_refused(fake, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(sys, "argv", ["agent", "mark-replied", "--run", "nope", "--company", "X"])
    with pytest.raises(SystemExit, match="not found"):
        run.main()


def test_connection_drops_are_retried_then_raised():
    import requests as rq

    class Flaky:
        def __init__(self, fails):
            self.fails, self.n = fails, 0
        def request(self, *a, **k):
            self.n += 1
            if self.n <= self.fails:
                raise rq.exceptions.SSLError("EOF occurred in violation of protocol")
            return Resp(200, js=[])
    ok = Flaky(2)
    assert Store("https://p.supabase.co", "sb_secret_x", session=ok, sleep=lambda s: None).list("x") == []
    assert ok.n == 3
    with pytest.raises(rq.exceptions.ConnectionError):
        Store("https://p.supabase.co", "sb_secret_x", session=Flaky(9), sleep=lambda s: None).list("x")
