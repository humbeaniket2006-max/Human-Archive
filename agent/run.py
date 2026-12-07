"""Command line entry point.

  python -m agent.run discover --industry industries/repair_servicing.yaml --city delhi_ncr
  python -m agent.run discover --industry ... --city ... --from-cache data/runs/<run>/discovered.json
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
from datetime import datetime
from pathlib import Path

import yaml

from . import output
from .discover import PlacesClient, discover
from .score import add_brand_note, rank, rank_key, score_company

ROOT = Path(__file__).resolve().parent.parent


def runs_dir() -> Path:
    """Where run folders live. DATA_DIR overrides it (e.g. a mounted disk on a host)."""
    return Path(os.environ.get("DATA_DIR") or ROOT / "data" / "runs")


def load_env() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"'))


def cmd_discover(args) -> None:
    cfg = yaml.safe_load(Path(args.industry).read_text())
    if args.city not in cfg["cities"]:
        raise SystemExit(f"City '{args.city}' not in config. Options: {', '.join(cfg['cities'])}")

    safe = lambda x: re.sub(r"[^a-zA-Z0-9_-]", "_", str(x))
    run_id = f"{safe(cfg['slug'])}_{safe(args.city)}_{datetime.now():%Y%m%d_%H%M%S}"
    run_dir = runs_dir() / run_id
    run_dir.mkdir(parents=True, exist_ok=True)
    args.run = str(run_dir)  # so main() pushes the new run folder to storage
    t0 = time.time()

    if args.from_cache:
        companies = output.load_json(Path(args.from_cache))
        stats = {"from_cache": args.from_cache, "companies": len(companies)}
        print(f"Loaded {len(companies)} companies from cache")
    else:
        client = PlacesClient()
        print(f"Discovering {cfg['industry']} in {cfg['cities'][args.city]['label']}")
        raw_path = run_dir / "raw_places.jsonl"

        def keep_raw(query, places):
            with raw_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps({"query": query, "places": places}, ensure_ascii=False) + "\n")

        companies, stats = discover(cfg, args.city, client, max_queries=args.max_queries, on_results=keep_raw)

    for c in companies:
        score_company(c, cfg)
        add_brand_note(c)
    ranked = clean_and_rank(companies, cfg, run_dir)

    output.save_json(ranked, run_dir / "discovered.json")
    output.save_csv(ranked, run_dir / "discovered.csv")
    stats["seconds"] = round(time.time() - t0, 1)
    (run_dir / "run_log.json").write_text(json.dumps(stats, indent=2))

    print(f"\n{len(ranked)} companies kept. Top 10:")
    for i, c in enumerate(ranked[:10], 1):
        print(f"  {i:>2}. {c.name.value}  [{c.sub_type}]  sites={c.n_sites}  score={c.score}")
    print(f"\nStats: {stats}\nSaved to {run_dir}")

    if args.sheet_id or os.environ.get("SHEET_ID"):
        output.push_sheet_or_warn(ranked, args.sheet_id or os.environ["SHEET_ID"], f"{run_id}_discovered"[:90])


def clean_and_rank(companies, cfg: dict, run_dir: Path) -> list:
    """Apply the cleaning rules (agent/clean.py), log removed rows, then rank with the per-sub-type quota."""
    from .clean import clean, write_removed

    kept, removed = clean(companies, cfg)
    write_removed(removed, run_dir / "removed_rows.csv")
    for c in kept:  # merged duplicates gained sites: rescore
        score_company(c, cfg)
        add_brand_note(c)
    disc = cfg.get("discovery", {})
    reasons = {}
    for _, r in removed:
        k = r.split(" (")[0].split(":")[0]
        reasons[k] = reasons.get(k, 0) + 1
    print(f"Cleaned: {len(removed)} rows removed {reasons}; {len(kept)} kept. See removed_rows.csv")
    return rank(kept, keep=disc.get("keep_top", 120), quota=disc.get("per_sub_type_quota", 0),
                sub_types=[st["name"] for st in cfg["sub_types"]])


def cmd_clean(args) -> None:
    """Clean an existing run's discovered.json with the current rules and re-rank it (no API calls)."""
    cfg = yaml.safe_load(Path(args.industry).read_text())
    run_dir = Path(args.run)
    backup = run_dir / "discovered_before_clean.json"
    if not backup.exists():
        backup.write_text((run_dir / "discovered.json").read_text())
    companies = output.load_json(backup)  # always clean from the original list
    for c in companies:
        c.status, c.status_reason = "discovered", ""
        score_company(c, cfg)
        add_brand_note(c)
    ranked = clean_and_rank(companies, cfg, run_dir)
    output.save_json(ranked, run_dir / "discovered.json")
    output.save_csv(ranked, run_dir / "discovered.csv")
    counts = {}
    for c in ranked:
        counts[c.sub_type] = counts.get(c.sub_type, 0) + 1
    print(f"{len(ranked)} companies after cleaning, by sub-type: {counts}\nSaved discovered.json in {run_dir}")


def cmd_enrich(args) -> None:
    from .enrich import enrich_all

    cfg = yaml.safe_load(Path(args.industry).read_text())
    run_dir = Path(args.run)
    companies = output.load_json(run_dir / "discovered.json")
    if args.top:
        cfg.setdefault("llm", {})["enrich_top"] = args.top
    if getattr(args, "cached_only", False):  # use only companies already researched (no new API calls)
        from .enrich import cache_path

        companies = [c for c in companies if cache_path(run_dir, c.key).exists()]
        cfg.setdefault("llm", {})["enrich_top"] = len(companies)
    t0 = time.time()
    print(f"Researching top {cfg.get('llm', {}).get('enrich_top', 80)} of {len(companies)} companies")
    researched, stats = enrich_all(companies, cfg, run_dir)

    # Final list: drop excluded; a verified person moves a company up (it can be contacted today).
    keep = [c for c in researched if c.status != "excluded"]
    keep.sort(key=lambda c: rank_key(c, 8 if c.status == "verified" else 0), reverse=True)
    final = keep[: cfg.get("final_count", 50)]
    n = len(final)
    for i, c in enumerate(final):
        c.priority = "High" if i < n * 0.3 else "Medium" if i < n * 0.7 else "Low"

    output.save_json(researched, run_dir / "enriched.json")
    output.save_json(final, run_dir / "final.json")
    output.save_csv(final, run_dir / "final.csv")
    counts = {}
    for c in final:
        counts[c.status] = counts.get(c.status, 0) + 1
    stats.update(seconds=round(time.time() - t0, 1), final=len(final), final_by_status=counts)
    log_path = run_dir / "run_log.json"
    log = json.loads(log_path.read_text()) if log_path.exists() else {}
    log["enrich"] = stats
    log_path.write_text(json.dumps(log, indent=2))

    print(f"\nFinal {len(final)}: {counts}")
    for i, c in enumerate(final[:10], 1):
        who = (c.contact.value or {}).get("name") or (c.contact.value or {}).get("title", "")
        print(f"  {i:>2}. {c.name.value}  [{c.status}]  {who}  score={c.score}")
    print(f"\nUsage: {stats}\nSaved final.csv in {run_dir}")
    if stats.get("stopped"):  # partial output is saved above; exit non-zero and skip the Sheet push
        raise SystemExit(f"\nRun stopped early: {stats['stopped']}\nFix the cause and rerun enrich: finished companies are cached.")
    if args.sheet_id or os.environ.get("SHEET_ID"):
        output.push_sheet_or_warn(final, args.sheet_id or os.environ["SHEET_ID"], run_dir.name[:80] + "_final")


def cmd_draft(args) -> None:
    """Write the opening email and LinkedIn note for each company into final.json/final.csv and check them."""
    from . import outreach

    cfg = yaml.safe_load(Path(args.industry).read_text())
    run_dir = Path(args.run)
    final = output.load_json(run_dir / "final.json")
    limit = int(cfg.get("outreach", {}).get("linkedin_note_limit", 300))
    bad = 0
    for i, c in enumerate(final, 1):
        em, note = outreach.email(cfg, c), outreach.linkedin_note(cfg, c)
        c.opening_message = f"Subject: {em['subject']}\n\n{em['text']}\n\n--- LinkedIn note ---\n{note}"
        issues = outreach.check_message(em["text"], "email") + outreach.check_message(note, "linkedin", limit)
        bad += bool(issues)
        print(f"\n#{i} {c.name.value}  [{c.status}]\nSubject: {em['subject']}\n{em['text']}\n"
              f"LinkedIn note ({len(note)} chars): {note}\nChecks: {'PASS' if not issues else '; '.join(issues)}")
    output.save_json(final, run_dir / "final.json")
    output.save_csv(final, run_dir / "final.csv")
    print(f"\nDrafted {len(final)}; {len(final) - bad} pass all checks. Saved to final.json / final.csv (Opening email / DM column).")


def _today(args):
    from datetime import date

    return date.fromisoformat(args.today) if getattr(args, "today", None) else date.today()


def cmd_send(args) -> None:
    """Send the opening email and/or LinkedIn invitation. Every send goes to the test recipient(s) in .env."""
    from . import outreach

    cfg = yaml.safe_load(Path(args.industry).read_text())
    channels = ["email", "linkedin"] if args.channel == "both" else [args.channel]
    if len(channels) == 2 and args.test_recipient:
        raise SystemExit("With --channel both, use --test-email and --test-linkedin instead of --test-recipient.")
    to = {}
    if "email" in channels:
        to["email"] = outreach.check_test_recipient(args.test_email or args.test_recipient, "EMAIL_TEST_RECIPIENT")
    if "linkedin" in channels:
        to["linkedin"] = outreach.check_test_recipient(args.test_linkedin or args.test_recipient, "LINKEDIN_TEST_RECIPIENT")

    days = cfg.get("outreach", {}).get("followup_days", [3, 7])
    limit = int(cfg.get("outreach", {}).get("linkedin_note_limit", 300))
    companies = output.load_json(Path(args.run) / "final.json")[: args.limit] if args.run else [None]
    for c in companies:
        label = c.name.value if c else "(no run: generic message)"
        if "email" in channels:
            em = outreach.email(cfg, c)
            print(f"\n{label}\nEmail to (test recipient): {to['email']}\nSubject: {em['subject']}\n{em['text']}")
            if not args.dry_run:
                from .brevo import Brevo

                mid = Brevo().send(to["email"], em["subject"], em["text"])
                print(f"Brevo message id: {mid}")
                if args.run and c:
                    e = outreach.record(Path(args.run), c, "email_opening", to["email"], {"message_id": mid},
                                        _today(args), days)
                    print(f"Follow-ups scheduled: {e['schedule']}")
        if "linkedin" in channels:
            note = outreach.linkedin_note(cfg, c)
            print(f"\n{label}\nLinkedIn to (test recipient): {to['linkedin']}\nNote ({len(note)} chars): {note}")
            if not args.dry_run:
                from .unipile import Unipile, UnipileError

                li = Unipile()
                user = li.resolve_user(to["linkedin"])
                try:
                    res = li.send_invitation(user["id"], note, limit)
                    step = "linkedin_invite"
                except UnipileError as err:
                    # already connected (or an invite is pending): send a message instead of an invitation
                    if err.status != 409 and not any(w in (err.error_type + str(err)).lower() for w in ("already", "connected", "conflict")):
                        raise
                    print(f"Invitation not possible ({err}); sending a message instead.")
                    res, step = li.send_message(user["id"], note), "linkedin_message"
                print(f"Unipile {step}: {res}")
                if args.run and c:
                    outreach.record(Path(args.run), c, step, to["linkedin"], res, _today(args), days)


def cmd_followup(args) -> None:
    """Send follow-ups due today (day 3, day 7) to the test email; stop on reply, bounce or unsubscribe."""
    from . import outreach

    cfg = yaml.safe_load(Path(args.industry).read_text())
    to = outreach.check_test_recipient(args.test_recipient, "EMAIL_TEST_RECIPIENT")
    run_dir = Path(args.run)
    final = output.load_json(run_dir / "final.json") if (run_dir / "final.json").exists() else []
    brevo = None
    if not (args.dry_run and args.no_events):  # real sends always check events first
        from .brevo import Brevo

        brevo = Brevo()
    today = _today(args)
    print(f"Follow-ups for {today.isoformat()}{' (dry run: nothing is sent)' if args.dry_run else ''}:")
    acts = outreach.followups(run_dir, cfg, {c.key: c for c in final}, today, to, brevo, args.dry_run)
    print(f"{len(acts)} {'would be sent' if args.dry_run else 'sent'}.")


def cmd_mark_replied(args) -> None:
    from . import outreach

    key = outreach.mark_replied(Path(args.run), args.company)
    print(f"Marked {args.company!r} as replied ({key}); its follow-ups are stopped.")


def cmd_sheet(args) -> None:
    """Push a run's final.json (or discovered.json) to a named tab of the Google Sheet."""
    run_dir = Path(args.run)
    src = run_dir / ("final.json" if (run_dir / "final.json").exists() else "discovered.json")
    sheet_id = args.sheet_id or os.environ.get("SHEET_ID", "")
    if not sheet_id:
        raise SystemExit("SHEET_ID is not set (or pass --sheet-id).")
    rows = output.load_json(src)
    if not output.push_sheet_or_warn(rows, sheet_id, args.tab):
        raise SystemExit("Sheet push failed; see the message above.")
    print(f"{len(rows)} rows from {src.name} written to tab {args.tab!r}")


def resolve_run(run: str) -> Path:
    """--run takes a folder path or a bare run id (looked up in runs_dir())."""
    p = Path(run)
    if p.is_dir() or len(p.parts) > 1:
        return p
    return runs_dir() / run


def synced(args):
    """Pull the run folder from Supabase Storage before a command and push changes after (if configured)."""
    from contextlib import contextmanager

    from .store import Store

    @contextmanager
    def ctx():
        store = Store.from_env()
        before, run_dir = {}, None
        if store and getattr(args, "run", None):
            run_dir = resolve_run(args.run)
            if not store.run_exists(run_dir.name):
                if not run_dir.is_dir():
                    raise SystemExit(f"Run {run_dir.name!r} not found locally or in Supabase Storage.")
            else:
                before = store.pull(run_dir.name, run_dir)
                print(f"Pulled {len(before)} files of {run_dir.name} from Supabase Storage")
        try:
            yield
        finally:
            if store and getattr(args, "run", None):
                run_dir = resolve_run(args.run)
                if run_dir.is_dir():
                    store.ensure_bucket()
                    n = store.push(run_dir, before)
                    print(f"Saved {n} changed files of {run_dir.name} to Supabase Storage")
    return ctx()


def cmd_preflight(args) -> None:
    from .preflight import run_preflight

    if not run_preflight():
        raise SystemExit("Preflight failed: fix the items marked MISSING or FAIL.")
    print("Preflight OK")


def main() -> None:
    load_env()
    p = argparse.ArgumentParser(prog="agent")
    sub = p.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("discover", help="Step 1: find and rank businesses")
    d.add_argument("--industry", required=True, help="path to an industry YAML config")
    d.add_argument("--city", required=True, help="city id from the config, e.g. delhi_ncr")
    d.add_argument("--max-queries", type=int, default=None, help="cap searches for a quick test")
    d.add_argument("--from-cache", default=None, help="reuse a discovered.json instead of calling the API")
    d.add_argument("--sheet-id", default=None, help="Google Sheet id to write results to")
    d.set_defaults(func=cmd_discover)
    e = sub.add_parser("enrich", help="Step 2: research, find and verify decision-makers, pick the final list")
    e.add_argument("--industry", required=True)
    e.add_argument("--run", required=True, help="run folder from the discover step, e.g. data/runs/<run_id>")
    e.add_argument("--top", type=int, default=None, help="research only the top N (quick test)")
    e.add_argument("--cached-only", action="store_true", help="use only companies already researched in this run")
    e.add_argument("--sheet-id", default=None)
    e.set_defaults(func=cmd_enrich)
    cl = sub.add_parser("clean", help="clean an existing run with the current rules and re-rank it (no API calls)")
    cl.add_argument("--industry", required=True)
    cl.add_argument("--run", required=True)
    cl.set_defaults(func=cmd_clean)
    sh = sub.add_parser("sheet", help="push a run's final rows to a named Google Sheet tab")
    sh.add_argument("--run", required=True)
    sh.add_argument("--tab", required=True, help="tab name, created if missing, replaced if present")
    sh.add_argument("--sheet-id", default=None)
    sh.set_defaults(func=cmd_sheet)
    pf = sub.add_parser("preflight", help="check env vars (names only) and ping each service once")
    pf.set_defaults(func=cmd_preflight)
    dr = sub.add_parser("draft", help="Step 3a: write and check the opening email and LinkedIn note per company")
    dr.add_argument("--industry", required=True)
    dr.add_argument("--run", required=True)
    dr.set_defaults(func=cmd_draft)
    s = sub.add_parser("send", help="Step 3: send the opening message to your TEST recipient only")
    s.add_argument("--industry", required=True)
    s.add_argument("--channel", choices=["linkedin", "email", "both"], required=True)
    s.add_argument("--test-recipient", default="",
                   help="your own LinkedIn profile URL or email; must match LINKEDIN_TEST_RECIPIENT / EMAIL_TEST_RECIPIENT")
    s.add_argument("--test-email", default="", help="with --channel both: your test email (must match EMAIL_TEST_RECIPIENT)")
    s.add_argument("--test-linkedin", default="", help="with --channel both: your test profile (must match LINKEDIN_TEST_RECIPIENT)")
    s.add_argument("--today", default=None, help="YYYY-MM-DD; day 0 of the follow-up schedule (default today)")
    s.add_argument("--run", default=None, help="run folder; notes are built from its final.json")
    s.add_argument("--limit", type=int, default=1, help="how many companies' messages to send (default 1)")
    s.add_argument("--dry-run", action="store_true", help="print the messages, send nothing")
    s.set_defaults(func=cmd_send)
    f = sub.add_parser("followup", help="Step 3c: send follow-ups due today to your TEST email (cron-friendly)")
    f.add_argument("--industry", required=True)
    f.add_argument("--run", required=True)
    f.add_argument("--test-recipient", required=True, help="your test email; must match EMAIL_TEST_RECIPIENT")
    f.add_argument("--today", default=None, help="YYYY-MM-DD to simulate a date (default today)")
    f.add_argument("--dry-run", action="store_true", help="show what would send, send nothing")
    f.add_argument("--no-events", action="store_true", help="skip the Brevo bounce/unsubscribe check (dry runs only)")
    f.set_defaults(func=cmd_followup)
    m = sub.add_parser("mark-replied", help="stop a company's sequence by hand when a reply comes in")
    m.add_argument("--run", required=True)
    m.add_argument("--company", required=True, help="company name as in the sheet, or its key")
    m.set_defaults(func=cmd_mark_replied)
    args = p.parse_args()
    if getattr(args, "run", None):
        args.run = str(resolve_run(args.run))
    with synced(args):
        args.func(args)


if __name__ == "__main__":
    main()
