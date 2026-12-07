"""Write results: JSON (full provenance), CSV (sheet columns) and optionally Google Sheets."""
from __future__ import annotations

import csv
import json
import os
from pathlib import Path

from .schema import SHEET_COLUMNS, Company


def _contact_str(s) -> str:
    v = s.value or {}
    if not v:
        return ""
    return ", ".join(x for x in [v.get("name", ""), v.get("title", ""), v.get("email", ""), v.get("phone", ""), v.get("linkedin", "")] if x)


def cell(v):
    """Stop spreadsheet formula injection: a business can name itself '=HYPERLINK(...)' on Maps."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def to_row(rank: int, c: Company) -> list:
    link = c.website.value or (c.sites[0].maps_url if c.sites else "")
    sources = sorted({c.name.source, c.website.source, c.contact.source, c.backup_contact.source} - {""})
    tasks = c.tasks.value if isinstance(c.tasks.value, list) else []
    return [cell(x) for x in [
        rank, c.name.value, link, c.sub_type, c.city, c.n_sites,
        c.workers.value, c.workers.evidence, "; ".join(tasks), c.why,
        _contact_str(c.contact), _contact_str(c.backup_contact), " | ".join(sources),
        c.first_channel, c.opening_message, c.priority,
        "Yes" if c.checked_by_human else "No", c.edited_by_hand or "No",
        c.status, c.status_reason, c.score,
    ]]


def save_json(companies: list[Company], path: Path) -> None:
    path.write_text(json.dumps([c.to_dict() for c in companies], indent=2, ensure_ascii=False))


def load_json(path: Path) -> list[Company]:
    return [Company.from_dict(d) for d in json.loads(Path(path).read_text())]


def save_csv(companies: list[Company], path: Path) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(SHEET_COLUMNS)
        for i, c in enumerate(companies, 1):
            w.writerow(to_row(i, c))


def push_sheet(companies: list[Company], sheet_id: str, tab: str) -> str:
    """Needs GOOGLE_SERVICE_ACCOUNT_JSON (path) and the sheet shared with that service account's email."""
    import gspread  # optional dependency

    gc = gspread.service_account(filename=os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    sh = gc.open_by_key(sheet_id)
    try:
        ws = sh.worksheet(tab)
        ws.clear()
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=tab, rows=max(100, len(companies) + 5), cols=len(SHEET_COLUMNS))
    rows = [SHEET_COLUMNS] + [to_row(i, c) for i, c in enumerate(companies, 1)]
    ws.update(values=rows, range_name="A1", value_input_option="RAW")
    return f"https://docs.google.com/spreadsheets/d/{sheet_id}"


def google_reason(e: Exception) -> str:
    """Google's own error message, which gspread hides inside PermissionError (e.g. 'Sheets API disabled')."""
    for x in (e, e.__cause__, e.__context__):
        resp = getattr(x, "response", None)
        if resp is not None:
            try:
                err = resp.json().get("error", {})
                return f"{err.get('code', '')} {err.get('status', '')}: {err.get('message', '')}".strip()[:400]
            except Exception:
                return str(getattr(resp, "text", ""))[:400]
    return ""


def push_sheet_or_warn(companies: list[Company], sheet_id: str, tab: str, log=print) -> str:
    """Push to the Sheet; on failure print why and how to fix it instead of crashing a run whose files are saved."""
    try:
        url = push_sheet(companies, sheet_id, tab)
        log(f"Sheet updated: {url} (tab {tab})")
        return url
    except Exception as e:
        hint = ""
        reason = google_reason(e)
        if reason and ("has not been used" in reason or "disabled" in reason):
            hint = f": {reason}"
        elif type(e).__name__ == "PermissionError":
            try:
                email = json.loads(Path(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"]).read_text())["client_email"]
                hint = f": share the Sheet with {email} as Editor"
            except Exception:
                hint = ": share the Sheet with the service account's client_email as Editor"
        log(f"Sheet push skipped ({type(e).__name__}{hint}). Local files are saved.")
        return ""
