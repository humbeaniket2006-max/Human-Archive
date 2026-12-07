"""Offline tests for preflight: env report never prints values; each ping parses the real response shapes."""
from pathlib import Path

import yaml

from agent import llm, preflight

ROOT = Path(__file__).parent.parent


class Resp:
    def __init__(self, code, body):
        self.status_code, self._body, self.text = code, body, str(body)

    def json(self):
        return self._body


def test_env_report_names_only(monkeypatch):
    for k in preflight.REQUIRED:
        monkeypatch.setenv(k, "secret-value-xyz")
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", str(ROOT / "pyproject.toml"))  # any existing file
    monkeypatch.delenv("REPLY_TO_EMAIL")
    rows = dict(preflight.env_report())
    assert rows["REPLY_TO_EMAIL"] == "MISSING" and rows["BREVO_API_KEY"] == "OK"
    assert not any("secret-value-xyz" in v for v in rows.values())


def test_missing_service_account_file_reported(monkeypatch):
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", "no_such_file.json")
    assert dict(preflight.env_report())["GOOGLE_SERVICE_ACCOUNT_JSON file"].startswith("MISSING")


def test_unipile_v2_accounts_are_under_data(monkeypatch):
    monkeypatch.setenv("UNIPILE_BASE_URL", "https://api.unipile.com/v2")
    monkeypatch.setenv("UNIPILE_API_KEY", "k")
    monkeypatch.setenv("UNIPILE_ACCOUNT_ID", "acc_ABC")
    body = {"object": "List", "has_more": False, "data": [{"id": "acc_ABC", "provider": "linkedin", "status": "running"}]}
    monkeypatch.setattr(preflight.requests, "get", lambda *a, **k: Resp(200, body))
    assert "provider=linkedin" in preflight.ping_unipile()


def test_llm_ping_leaves_room_for_reasoning(monkeypatch):
    seen = {}

    class FakeLLM:
        model, usage = "m", {"input_tokens": 1, "output_tokens": 1}

        def __init__(self, **k):
            pass

        def complete(self, system, prompt, max_tokens):
            seen["max_tokens"] = max_tokens
            return "ok"

    monkeypatch.setattr(llm, "LLM", FakeLLM)
    preflight.ping_llm()
    assert seen["max_tokens"] >= 100


def test_failed_ping_is_reported_not_raised(monkeypatch):
    def boom():
        raise RuntimeError("HTTP 404")

    lines = []
    assert preflight.run_preflight(pings=[("X", boom)], log=lines.append) is False
    assert any("FAIL" in line and "HTTP 404" in line for line in lines)


def test_model_id_same_everywhere():
    cfg = yaml.safe_load((ROOT / "industries" / "repair_servicing.yaml").read_text())
    render = yaml.safe_load((ROOT / "render.yaml").read_text())
    render_model = next(e["value"] for e in render["services"][0]["envVars"] if e["key"] == "LLM_MODEL")
    assert cfg["llm"]["model"] == llm.DEFAULT_MODEL == render_model == "openai/gpt-oss-120b"


def test_sheet_failure_warns_instead_of_crashing(monkeypatch, tmp_path):
    from agent import output

    sa = tmp_path / "sa.json"
    sa.write_text('{"client_email": "bot@proj.iam.gserviceaccount.com"}')
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", str(sa))

    def denied(*a, **k):
        raise PermissionError()

    monkeypatch.setattr(output, "push_sheet", denied)
    lines = []
    assert output.push_sheet_or_warn([], "sheet-id", "tab", log=lines.append) == ""
    assert "share the Sheet with bot@proj.iam.gserviceaccount.com" in lines[0]


def test_sheet_warning_shows_googles_reason(monkeypatch, tmp_path):
    from agent import output

    class GResp:
        text = ""

        def json(self):
            return {"error": {"code": 403, "status": "PERMISSION_DENIED",
                              "message": "Google Sheets API has not been used in project 123 before or it is disabled."}}

    class APIError(Exception):
        response = GResp()

    def disabled(*a, **k):
        try:
            raise APIError()
        except APIError as inner:
            raise PermissionError() from inner

    sa = tmp_path / "sa.json"
    sa.write_text('{"client_email": "bot@proj.iam.gserviceaccount.com"}')
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", str(sa))
    monkeypatch.setattr(output, "push_sheet", disabled)
    lines = []
    output.push_sheet_or_warn([], "id", "tab", log=lines.append)
    assert "Sheets API has not been used" in lines[0] and "share the Sheet" not in lines[0]
