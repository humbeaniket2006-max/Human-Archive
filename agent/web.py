"""Small HTTP front end so the agent can run as a web service (e.g. Render free plan).

  gunicorn agent.web:app --bind 0.0.0.0:$PORT --workers 1 --threads 4

The dashboard page (/ and /static/) is public and holds no data: it asks for the token and calls the API.
Every other route except /healthz needs `Authorization: Bearer <ADMIN_TOKEN>`: run data holds contact details.
Jobs run the same CLI (`python -m agent.run ...`) in a subprocess, one at a time, with validated arguments only.
Keep one gunicorn worker: job state lives in this process.
With SUPABASE_URL and SUPABASE_SECRET_KEY set, run folders live in Supabase Storage (see agent/store.py):
the index lists them, downloads read them, and every job pulls and pushes its run folder.
Sends go only to EMAIL_TEST_RECIPIENT / LINKEDIN_TEST_RECIPIENT from the server's env, never to an address in the request.
"""
from __future__ import annotations

import hmac
import json
import os
import re
import subprocess
import sys
import threading
import uuid
from collections import deque
from datetime import datetime, timezone

from flask import Flask, Response, abort, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

from .output import to_row
from .run import ROOT, load_env, runs_dir
from .schema import SHEET_COLUMNS, Company
from .store import Store

load_env()
app = Flask(__name__)

INDUSTRIES = ROOT / "industries"
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,120}$")
SAFE_YAML = re.compile(r"^[a-z0-9_]{1,60}\.yaml$")
SAFE_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SAFE_TEXT = re.compile(r"^[^\x00-\x1f\x7f]{1,120}$")  # company names: printable, no control characters
DOWNLOADS = {"discovered.csv", "final.csv", "final.json", "run_log.json", "outreach_state.json"}

_jobs: dict[str, dict] = {}
_lock = threading.Lock()


def _require_token() -> None:
    expected = os.environ.get("ADMIN_TOKEN", "")
    if not expected:
        abort(503, "ADMIN_TOKEN is not set on the server")
    got = request.headers.get("Authorization", "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(got.encode(), expected.encode()):
        abort(401)


def _run_path(run_id: str):
    if not isinstance(run_id, str) or not SAFE_ID.match(run_id):
        abort(400, "bad run id")
    p = runs_dir() / run_id
    if not p.is_dir():
        store = Store.from_env()
        if not (store and store.run_exists(run_id)):
            abort(404, "run not found")
    return p


def _flag(body: dict, key: str) -> bool:
    v = body.get(key, False)
    if not isinstance(v, bool):
        abort(400, f"{key} must be true or false")
    return v


def _str_arg(body: dict, key: str, pattern: re.Pattern, what: str) -> str:
    v = body.get(key, "")
    if not isinstance(v, str) or not pattern.match(v):
        abort(400, f"bad {what}")
    return v


def _industry_arg(name: str) -> str:
    if not SAFE_YAML.match(name or "") or not (INDUSTRIES / name).is_file():
        abort(400, "industry must be a file name in industries/, e.g. repair_servicing.yaml")
    return f"industries/{name}"


def _int_arg(body: dict, key: str, lo: int = 1, hi: int = 500) -> int | None:
    v = body.get(key)
    if v is None:
        return None
    if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
        abort(400, f"{key} must be an integer from {lo} to {hi}")
    return v


def build_command(body: dict) -> list[str]:
    """Turn a job request into CLI args. Only known commands and validated values get through."""
    cmd = body.get("cmd")
    if cmd == "discover":
        city = body.get("city", "")
        if not SAFE_ID.match(city):
            abort(400, "bad city")
        args = ["discover", "--industry", _industry_arg(body.get("industry", "")), "--city", city]
        mq = _int_arg(body, "max_queries")
        if mq:
            args += ["--max-queries", str(mq)]
        return args
    if cmd == "enrich":
        run = _run_path(body.get("run", ""))
        args = ["enrich", "--industry", _industry_arg(body.get("industry", "")), "--run", str(run)]
        top = _int_arg(body, "top")
        if top:
            args += ["--top", str(top)]
        return args
    if cmd == "draft":
        return ["draft", "--industry", _industry_arg(body.get("industry", "")), "--run", str(_run_path(body.get("run", "")))]
    if cmd == "send":
        channel = body.get("channel")
        if channel not in ("email", "linkedin", "both"):
            abort(400, "channel must be email, linkedin or both")
        args = ["send", "--industry", _industry_arg(body.get("industry", "")), "--channel", channel]
        email, linkedin = os.environ.get("EMAIL_TEST_RECIPIENT", ""), os.environ.get("LINKEDIN_TEST_RECIPIENT", "")
        if channel in ("email", "both") and not email:
            abort(400, "EMAIL_TEST_RECIPIENT is not set on the server")
        if channel in ("linkedin", "both") and not linkedin:
            abort(400, "LINKEDIN_TEST_RECIPIENT is not set on the server")
        if channel == "both":
            args += ["--test-email", email, "--test-linkedin", linkedin]
        else:
            args += ["--test-recipient", email if channel == "email" else linkedin]
        if body.get("run"):
            args += ["--run", str(_run_path(body["run"]))]
        limit = _int_arg(body, "limit", 1, 5)
        if limit:
            args += ["--limit", str(limit)]
        if body.get("today"):
            args += ["--today", _str_arg(body, "today", SAFE_DATE, "today (YYYY-MM-DD)")]
        if _flag(body, "dry_run"):
            args.append("--dry-run")
        return args
    if cmd == "followup":
        email = os.environ.get("EMAIL_TEST_RECIPIENT", "")
        if not email:
            abort(400, "EMAIL_TEST_RECIPIENT is not set on the server")
        args = ["followup", "--industry", _industry_arg(body.get("industry", "")),
                "--run", str(_run_path(body.get("run", ""))), "--test-recipient", email]
        if body.get("today"):
            args += ["--today", _str_arg(body, "today", SAFE_DATE, "today (YYYY-MM-DD)")]
        if _flag(body, "dry_run"):
            args.append("--dry-run")
        return args
    if cmd == "mark-replied":
        return ["mark-replied", "--run", str(_run_path(body.get("run", ""))),
                "--company=" + _str_arg(body, "company", SAFE_TEXT, "company")]  # '=' form: a leading '-' stays a value
    if cmd == "sheet":
        return ["sheet", "--run", str(_run_path(body.get("run", ""))), "--tab=" + _str_arg(body, "tab", SAFE_ID, "tab")]
    if cmd == "preflight":
        return ["preflight"]
    abort(400, "cmd must be one of: discover, enrich, draft, send, followup, mark-replied, sheet, preflight")


def _start(args: list[str]) -> dict:
    job = {"id": uuid.uuid4().hex[:12], "args": args, "status": "running", "returncode": None,
           "started": datetime.now(timezone.utc).isoformat(timespec="seconds"), "log": deque(maxlen=300)}

    def work():
        proc = subprocess.Popen([sys.executable, "-m", "agent.run", *args], cwd=ROOT,  # nosec B603: fixed argv, validated values
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for line in proc.stdout:
            job["log"].append(line.rstrip())
        job["returncode"] = proc.wait()
        job["status"] = "done" if job["returncode"] == 0 else "failed"

    threading.Thread(target=work, daemon=True).start()
    return job


def _public(job: dict) -> dict:
    return {k: (list(v) if k == "log" else v) for k, v in job.items()}


@app.errorhandler(HTTPException)
def http_error(e: HTTPException):
    return jsonify(error=e.description, status=e.code), e.code


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("Content-Security-Policy",
                            "default-src 'self'; img-src 'self' blob: data:; frame-ancestors 'none'; base-uri 'none'")
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")
    return resp


@app.get("/healthz")
def healthz():
    return jsonify(ok=True)


@app.get("/favicon.ico")
def favicon():
    return app.send_static_file("favicon.svg")


@app.get("/")
def dashboard():
    return app.send_static_file("index.html")


def _read_run_file(run_id: str, name: str) -> bytes | None:
    f = _run_path(run_id) / name
    if f.is_file():
        return f.read_bytes()
    store = Store.from_env()
    return store.get(f"{run_id}/{name}") if store else None


@app.get("/api/runs/<run_id>/rows")
def rows(run_id: str):
    """The run's companies as Sheet rows: final.json if it exists, else discovered.json."""
    _require_token()
    for name in ("final.json", "discovered.json"):
        data = _read_run_file(run_id, name)
        if data is not None:
            companies = [Company.from_dict(d) for d in json.loads(data)]
            return jsonify(source=name, columns=SHEET_COLUMNS,
                           rows=[to_row(i, c) for i, c in enumerate(companies, 1)])
    abort(404, "no final.json or discovered.json in this run yet")


@app.get("/api/runs")
def index():
    _require_token()
    base = runs_dir()
    local = {p.name: sorted(f.name for f in p.iterdir() if f.name in DOWNLOADS)
             for p in (base.iterdir() if base.is_dir() else []) if p.is_dir()}
    runs = dict(local)
    store = Store.from_env()
    if store:
        for rid in store.list_runs():
            runs[rid] = sorted(set(local.get(rid, [])) | {e["name"] for e in store.list(rid) if e["name"] in DOWNLOADS})
    return jsonify(
        industries=sorted(p.name for p in INDUSTRIES.glob("*.yaml")),
        storage="supabase" if store else "local disk (wiped on restart)",
        runs=[{"id": rid, "files": files} for rid, files in sorted(runs.items(), reverse=True)],
        jobs=[{k: j[k] for k in ("id", "status", "started", "args")} for j in _jobs.values()],
    )


@app.get("/runs/<run_id>/<name>")
def download(run_id: str, name: str):
    _require_token()
    if name not in DOWNLOADS:
        abort(404)
    f = _run_path(run_id) / name
    if f.is_file():
        return send_file(f, as_attachment=name.endswith(".csv"))
    data = _read_run_file(run_id, name)
    if data is None:
        abort(404)
    mime = "text/csv" if name.endswith(".csv") else "application/json"
    headers = {"Content-Disposition": f"attachment; filename={name}"} if name.endswith(".csv") else {}
    return Response(data, mimetype=mime, headers=headers)


@app.post("/jobs")
def create_job():
    _require_token()
    args = build_command(request.get_json(silent=True) or {})
    with _lock:
        if any(j["status"] == "running" for j in _jobs.values()):
            abort(409, "a job is already running")
        job = _start(args)
        _jobs[job["id"]] = job
    return jsonify(_public(job)), 202


@app.get("/jobs/<job_id>")
def get_job(job_id: str):
    _require_token()
    job = _jobs.get(job_id)
    if not job:
        abort(404)
    return jsonify(_public(job))
