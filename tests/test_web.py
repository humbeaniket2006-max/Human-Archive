"""Offline tests for the web front end: auth, input validation, and that jobs run only validated CLI args."""
import pytest

from agent import web


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_TOKEN", "secret-token")
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    (tmp_path / "run_a").mkdir()
    (tmp_path / "run_a" / "final.csv").write_text("Rank,Company name\n")
    web._jobs.clear()
    started = []
    monkeypatch.setattr(web, "_start", lambda args: started.append(args) or
                        {"id": "job1", "args": args, "status": "running", "returncode": None, "started": "t", "log": []})
    c = web.app.test_client()
    c.started = started
    return c


AUTH = {"Authorization": "Bearer secret-token"}


def test_healthz_is_public(client):
    assert client.get("/healthz").get_json() == {"ok": True}


def test_everything_else_needs_the_token(client):
    assert client.get("/api/runs").status_code == 401
    assert client.get("/api/runs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/runs/run_a/rows").status_code == 401
    assert client.post("/jobs", json={"cmd": "discover"}).status_code == 401
    assert client.get("/runs/run_a/final.csv").status_code == 401


def test_no_admin_token_disables_access(client, monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN")
    assert client.get("/api/runs", headers=AUTH).status_code == 503


def test_index_and_download(client):
    r = client.get("/api/runs", headers=AUTH).get_json()
    assert r["runs"] == [{"id": "run_a", "files": ["final.csv"]}]
    assert "repair_servicing.yaml" in r["industries"]
    assert client.get("/runs/run_a/final.csv", headers=AUTH).status_code == 200


def test_download_blocks_traversal_and_unlisted_files(client):
    assert client.get("/runs/run_a/.env", headers=AUTH).status_code == 404
    assert client.get("/runs/..%2F..%2Fetc/final.csv", headers=AUTH).status_code in (400, 404)
    assert client.get("/runs/missing/final.csv", headers=AUTH).status_code == 404


def test_job_builds_validated_cli_args(client):
    r = client.post("/jobs", headers=AUTH, json={"cmd": "discover", "industry": "repair_servicing.yaml",
                                                 "city": "delhi_ncr", "max_queries": 3})
    assert r.status_code == 202
    assert client.started[0] == ["discover", "--industry", "industries/repair_servicing.yaml",
                                 "--city", "delhi_ncr", "--max-queries", "3"]


@pytest.mark.parametrize("body", [
    {"cmd": "rm"},
    {"cmd": "discover", "industry": "../.env", "city": "delhi_ncr"},
    {"cmd": "discover", "industry": "repair_servicing.yaml", "city": "delhi; rm -rf /"},
    {"cmd": "discover", "industry": "repair_servicing.yaml", "city": "delhi_ncr", "max_queries": "3"},
    {"cmd": "enrich", "industry": "repair_servicing.yaml", "run": "../run_a"},
])
def test_bad_job_requests_are_rejected(client, body):
    assert client.post("/jobs", headers=AUTH, json=body).status_code == 400
    assert client.started == []


def test_one_job_at_a_time(client):
    body = {"cmd": "enrich", "industry": "repair_servicing.yaml", "run": "run_a", "top": 5}
    assert client.post("/jobs", headers=AUTH, json=body).status_code == 202
    assert client.post("/jobs", headers=AUTH, json=body).status_code == 409


def test_send_uses_server_test_recipients_only(client, monkeypatch):
    monkeypatch.setenv("EMAIL_TEST_RECIPIENT", "me@example.com")
    monkeypatch.setenv("LINKEDIN_TEST_RECIPIENT", "https://www.linkedin.com/in/me/")
    r = client.post("/jobs", headers=AUTH, json={"cmd": "send", "industry": "repair_servicing.yaml", "channel": "both",
                                                 "run": "run_a", "limit": 1, "dry_run": True,
                                                 "test_email": "someone@business.com"})
    assert r.status_code == 202
    args = client.started[0]
    assert args[args.index("--test-email") + 1] == "me@example.com"
    assert args[args.index("--test-linkedin") + 1] == "https://www.linkedin.com/in/me/"
    assert "someone@business.com" not in args and "--dry-run" in args


def test_send_refused_without_server_recipient_or_with_bad_values(client, monkeypatch):
    monkeypatch.delenv("EMAIL_TEST_RECIPIENT", raising=False)
    base = {"cmd": "send", "industry": "repair_servicing.yaml"}
    assert client.post("/jobs", headers=AUTH, json={**base, "channel": "email"}).status_code == 400
    monkeypatch.setenv("EMAIL_TEST_RECIPIENT", "me@example.com")
    assert client.post("/jobs", headers=AUTH, json={**base, "channel": "sms"}).status_code == 400
    assert client.post("/jobs", headers=AUTH, json={**base, "channel": "email", "limit": 50}).status_code == 400
    assert client.post("/jobs", headers=AUTH, json={**base, "channel": "email", "dry_run": "yes"}).status_code == 400
    assert client.post("/jobs", headers=AUTH, json={**base, "channel": "email", "today": "tomorrow"}).status_code == 400
    assert client.started == []


def test_followup_mark_replied_sheet_draft_jobs(client, monkeypatch, tmp_path):
    monkeypatch.setenv("EMAIL_TEST_RECIPIENT", "me@example.com")
    run_path = str(tmp_path / "run_a")
    ok = lambda body: client.post("/jobs", headers=AUTH, json=body).status_code == 202 and web._jobs.clear() is None
    assert ok({"cmd": "followup", "industry": "repair_servicing.yaml", "run": "run_a", "today": "2026-12-10"})
    assert client.started[-1] == ["followup", "--industry", "industries/repair_servicing.yaml", "--run", run_path,
                                  "--test-recipient", "me@example.com", "--today", "2026-12-10"]
    assert ok({"cmd": "mark-replied", "run": "run_a", "company": "-N. K Mobile"})
    assert client.started[-1] == ["mark-replied", "--run", run_path, "--company=-N. K Mobile"]
    assert ok({"cmd": "sheet", "run": "run_a", "tab": "final_50"})
    assert client.started[-1][-1] == "--tab=final_50"
    assert ok({"cmd": "draft", "industry": "repair_servicing.yaml", "run": "run_a"})
    assert ok({"cmd": "preflight"})
    bad = client.post("/jobs", headers=AUTH, json={"cmd": "mark-replied", "run": "run_a", "company": "a\nb"})
    assert bad.status_code == 400
    assert client.post("/jobs", headers=AUTH, json={"cmd": "rm"}).status_code == 400


def test_runs_and_downloads_come_from_supabase(client, monkeypatch, tmp_path):
    from tests.test_store import FakeSupabase
    from agent import store

    fake = FakeSupabase()
    fake.objects["ha-bd-runs/run_cloud/final.csv"] = b"Rank,Company name\n1,Shop\n"
    fake.objects["ha-bd-runs/run_cloud/cache/x.json"] = b"{}"
    monkeypatch.setenv("SUPABASE_URL", "https://proj.supabase.co")
    monkeypatch.setenv("SUPABASE_SECRET_KEY", "sb_secret_test")
    monkeypatch.setattr(store.requests, "request", fake.request)
    r = client.get("/api/runs", headers=AUTH).get_json()
    assert r["storage"] == "supabase"
    assert {"id": "run_cloud", "files": ["final.csv"]} in r["runs"]
    d = client.get("/runs/run_cloud/final.csv", headers=AUTH)
    assert d.status_code == 200 and b"Shop" in d.data
    assert client.get("/runs/run_cloud/final.json", headers=AUTH).status_code == 404
    assert client.get("/runs/run_gone/final.csv", headers=AUTH).status_code == 404
    # a job on a storage-only run is accepted (the CLI pulls it)
    monkeypatch.setenv("EMAIL_TEST_RECIPIENT", "me@example.com")
    assert client.post("/jobs", headers=AUTH, json={"cmd": "sheet", "run": "run_cloud", "tab": "t"}).status_code == 202


def test_dashboard_page_is_public_and_holds_no_data(client):
    r = client.get("/")
    assert r.status_code == 200 and b"ADMIN_TOKEN" in r.data and b"run_a" not in r.data
    assert "frame-ancestors 'none'" in r.headers["Content-Security-Policy"]
    assert client.get("/static/app.js").status_code == 200
    assert b"favicon.svg" in r.data
    assert client.get("/favicon.ico").mimetype == "image/svg+xml"


def test_errors_are_json(client):
    r = client.post("/jobs", headers=AUTH, json={"cmd": "rm"})
    assert r.status_code == 400 and "cmd must be one of" in r.get_json()["error"]


def test_rows_endpoint_returns_sheet_rows(client, tmp_path):
    from agent.schema import Company, Sourced

    c = Company(key="phone:1", name=Sourced("Shop A"), sub_type="repair", city="delhi_ncr")
    (tmp_path / "run_a" / "final.json").write_text(__import__("json").dumps([c.to_dict()]))
    d = client.get("/api/runs/run_a/rows", headers=AUTH).get_json()
    assert d["source"] == "final.json" and d["rows"][0][1] == "Shop A" and d["columns"][1] == "Company name"
    assert client.get("/api/runs/missing/rows", headers=AUTH).status_code == 404
