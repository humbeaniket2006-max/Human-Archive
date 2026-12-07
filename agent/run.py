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
from .score import rank, score_company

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
    ranked = rank(companies, keep=cfg.get("discovery", {}).get("keep_top", 120))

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


def cmd_enrich(args) -> None:
    from .enrich import enrich_all

    cfg = yaml.safe_load(Path(args.industry).read_text())
    run_dir = Path(args.run)
    companies = output.load_json(run_dir / "discovered.json")
    if args.top:
        cfg.setdefault("llm", {})["enrich_top"] = args.top
    t0 = time.time()
    print(f"Researching top {cfg.get('llm', {}).get('enrich_top', 80)} of {len(companies)} companies")
    researched, stats = enrich_all(companies, cfg, run_dir)

    # Final list: drop excluded; a verified person moves a company up (it can be contacted today).
    keep = [c for c in researched if c.status != "excluded"]
    keep.sort(key=lambda c: c.score + (8 if c.status == "verified" else 0), reverse=True)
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


def cmd_send(args) -> None:
    """Send the opening message. Every send goes to --test-recipient, which must match .env; never to a business."""
    from . import outreach

    cfg = yaml.safe_load(Path(args.industry).read_text())
    if args.channel != "linkedin":
        raise SystemExit("Only --channel linkedin is built so far; email (Brevo) comes next.")
    recipient = outreach.check_test_recipient(args.test_recipient, "LINKEDIN_TEST_RECIPIENT")

    companies = output.load_json(Path(args.run) / "final.json")[: args.limit] if args.run else [None]
    for c in companies:
        note = outreach.linkedin_note(cfg, c)
        label = c.name.value if c else "(no run: generic note)"
        print(f"\n{label}\nTo (test recipient): {recipient}\nNote ({len(note)} chars): {note}")
        if args.dry_run:
            continue
        from .unipile import Unipile

        li = Unipile()
        user = li.resolve_user(recipient)
        res = li.send_invitation(user["id"], note, int(cfg.get("outreach", {}).get("linkedin_note_limit", 300)))
        print(f"Invitation sent to {user['display_name'] or user['public_identifier']}: {res}")
        if args.run and c:
            outreach.record(Path(args.run), c, "linkedin_invite", recipient, res)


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
    e.add_argument("--sheet-id", default=None)
    e.set_defaults(func=cmd_enrich)
    pf = sub.add_parser("preflight", help="check env vars (names only) and ping each service once")
    pf.set_defaults(func=cmd_preflight)
    s = sub.add_parser("send", help="Step 3: send the opening message to your TEST recipient only")
    s.add_argument("--industry", required=True)
    s.add_argument("--channel", choices=["linkedin", "email"], required=True)
    s.add_argument("--test-recipient", required=True,
                   help="your own LinkedIn profile URL or email; must match LINKEDIN_TEST_RECIPIENT / EMAIL_TEST_RECIPIENT")
    s.add_argument("--run", default=None, help="run folder; notes are built from its final.json")
    s.add_argument("--limit", type=int, default=1, help="how many companies' messages to send (default 1)")
    s.add_argument("--dry-run", action="store_true", help="print the messages, send nothing")
    s.set_defaults(func=cmd_send)
    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
