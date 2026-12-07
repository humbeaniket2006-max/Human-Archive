"""Preflight: check env vars are present (never print values) and ping each service with one cheap call.

  python -m agent.run preflight
"""
from __future__ import annotations

import os
from pathlib import Path

import requests

REQUIRED = [
    "GOOGLE_PLACES_API_KEY", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL",
    "SHEET_ID", "GOOGLE_SERVICE_ACCOUNT_JSON",
    "BREVO_API_KEY", "BREVO_SENDER_EMAIL", "BREVO_SENDER_NAME", "REPLY_TO_EMAIL",
    "UNIPILE_API_KEY", "UNIPILE_BASE_URL", "UNIPILE_ACCOUNT_ID",
    "EMAIL_TEST_RECIPIENT", "LINKEDIN_TEST_RECIPIENT",
]
OPTIONAL = ["TAVILY_API_KEY", "SUPABASE_URL", "SUPABASE_SECRET_KEY", "SUPABASE_BUCKET"]


def env_report() -> list[tuple[str, str]]:
    rows = [(k, "OK" if os.environ.get(k, "").strip() else "MISSING") for k in REQUIRED]
    rows += [(k, "OK" if os.environ.get(k, "").strip() else "not set (optional)") for k in OPTIONAL]
    sa = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON", "")
    if sa and not Path(sa).is_file():
        rows.append(("GOOGLE_SERVICE_ACCOUNT_JSON file", f"MISSING (no file at {Path(sa).name})"))
    return rows


def _status(r) -> str:
    return f"HTTP {r.status_code}"


def ping_places() -> str:
    r = requests.post("https://places.googleapis.com/v1/places:searchText", timeout=30,
                      headers={"X-Goog-Api-Key": os.environ["GOOGLE_PLACES_API_KEY"], "X-Goog-FieldMask": "places.id"},
                      json={"textQuery": "mobile repair Gurgaon", "pageSize": 1, "regionCode": "IN"})
    if r.status_code != 200:
        raise RuntimeError(f"{_status(r)}: {r.text[:300]}")
    return f"{len(r.json().get('places', []))} place returned"


def ping_llm() -> str:
    from .llm import LLM

    llm = LLM(json_mode=False)
    # reasoning models (gpt-oss) spend tokens before answering, so leave room
    out = llm.complete("Reply with the single word ok.", "ping", max_tokens=200)
    return f"model {llm.model} replied {out.strip()[:20]!r} ({llm.usage['input_tokens']}+{llm.usage['output_tokens']} tokens)"


def ping_brevo() -> str:
    r = requests.get("https://api.brevo.com/v3/account", timeout=30,
                     headers={"api-key": os.environ["BREVO_API_KEY"], "accept": "application/json"})
    if r.status_code != 200:
        raise RuntimeError(f"{_status(r)}: {r.text[:300]}")
    plans = ", ".join(f"{p.get('type')} ({p.get('credits', '?')} credits)" for p in r.json().get("plan", []))
    return f"account OK; plan: {plans or 'unknown'}"


def ping_unipile() -> str:
    base = os.environ["UNIPILE_BASE_URL"].rstrip("/")
    r = requests.get(f"{base}/accounts", timeout=30,
                     headers={"X-API-KEY": os.environ["UNIPILE_API_KEY"], "accept": "application/json"})
    if r.status_code != 200:
        raise RuntimeError(f"{_status(r)}: {r.text[:300]}")
    acc = os.environ["UNIPILE_ACCOUNT_ID"]
    body = r.json()
    accounts = body.get("data") or body.get("items") or []   # v2 lists accounts under "data"
    match = [a for a in accounts if a.get("id") == acc]
    if not match:
        raise RuntimeError("UNIPILE_ACCOUNT_ID not found among this key's accounts")
    return f"account found: provider={match[0].get('provider')} status={match[0].get('status')}"


def ping_sheets() -> str:
    import gspread

    from .output import google_reason

    gc = gspread.service_account(filename=os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    try:
        sh = gc.open_by_key(os.environ["SHEET_ID"])
    except Exception as e:
        raise RuntimeError(google_reason(e) or f"{type(e).__name__}: share the Sheet with the service account as Editor") from e
    return f"opened sheet {sh.title!r} ({len(sh.worksheets())} tabs)"


def ping_supabase() -> str:
    from .store import Store

    store = Store.from_env()
    if not store:
        return "not configured: run folders stay on local disk"
    store.ensure_bucket()
    return f"bucket {store.bucket!r} ready, {len(store.list_runs())} runs stored"


PINGS = [("Google Places", ping_places), ("LLM (Groq)", ping_llm), ("Brevo", ping_brevo),
         ("Unipile v2", ping_unipile), ("Google Sheets", ping_sheets), ("Supabase", ping_supabase)]


def run_preflight(pings=PINGS, log=print) -> bool:
    ok = True
    log("Env vars:")
    for k, v in env_report():
        log(f"  {k:<34} {v}")
        ok &= not v.startswith("MISSING")
    log("Services:")
    for name, fn in pings:
        try:
            log(f"  {name:<16} OK    {fn()}")
        except Exception as e:  # report every service, then fail at the end
            ok = False
            log(f"  {name:<16} FAIL  {type(e).__name__}: {str(e)[:300]}")
    return ok
