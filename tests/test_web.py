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
    assert client.get("/").status_code == 401
    assert client.get("/", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post("/jobs", json={"cmd": "discover"}).status_code == 401
    assert client.get("/runs/run_a/final.csv").status_code == 401


def test_no_admin_token_disables_access(client, monkeypatch):
    monkeypatch.delenv("ADMIN_TOKEN")
    assert client.get("/", headers=AUTH).status_code == 503


def test_index_and_download(client):
    r = client.get("/", headers=AUTH).get_json()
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
