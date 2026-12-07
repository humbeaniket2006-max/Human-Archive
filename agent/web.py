"""Small HTTP front end so the agent can run as a web service (e.g. Render free plan).

  gunicorn agent.web:app --bind 0.0.0.0:$PORT --workers 1 --threads 4

Every route except /healthz needs `Authorization: Bearer <ADMIN_TOKEN>`: run data holds contact details.
Jobs run the same CLI (`python -m agent.run ...`) in a subprocess, one at a time, with validated arguments only.
Keep one gunicorn worker: job state lives in this process.
"""
from __future__ import annotations

import hmac
import os
import re
import subprocess
import sys
import threading
import uuid
from collections import deque
from datetime import datetime, timezone

from flask import Flask, abort, jsonify, request, send_file

from .run import ROOT, load_env, runs_dir

load_env()
app = Flask(__name__)

INDUSTRIES = ROOT / "industries"
SAFE_ID = re.compile(r"^[A-Za-z0-9_-]{1,120}$")
SAFE_YAML = re.compile(r"^[a-z0-9_]{1,60}\.yaml$")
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
    if not SAFE_ID.match(run_id or ""):
        abort(400, "bad run id")
    p = runs_dir() / run_id
    if not p.is_dir():
        abort(404, "run not found")
    return p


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
    abort(400, "cmd must be one of: discover, enrich")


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


@app.get("/healthz")
def healthz():
    return jsonify(ok=True)


@app.get("/")
def index():
    _require_token()
    base = runs_dir()
    runs = sorted((p for p in base.iterdir() if p.is_dir()), reverse=True) if base.is_dir() else []
    return jsonify(
        industries=sorted(p.name for p in INDUSTRIES.glob("*.yaml")),
        runs=[{"id": p.name, "files": sorted(f.name for f in p.iterdir() if f.name in DOWNLOADS)} for p in runs],
        jobs=[{k: j[k] for k in ("id", "status", "started", "args")} for j in _jobs.values()],
    )


@app.get("/runs/<run_id>/<name>")
def download(run_id: str, name: str):
    _require_token()
    if name not in DOWNLOADS:
        abort(404)
    f = _run_path(run_id) / name
    if not f.is_file():
        abort(404)
    return send_file(f, as_attachment=name.endswith(".csv"))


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
