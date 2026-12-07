# Human Archive BD agent: Claude Code handoff

This one file holds everything: the task, decisions made so far, every source file, and what is left to build.
All source files are already in this folder.

## The task

Human Archive BD Intern Assessment. Deadline: Mon 7 Dec 2026, 11:59 pm IST. Submit to shivangi@humanarchive.ai, subject "BD Intern Assessment - Aniket Humbe - Repair and Servicing".

Build an AI agent: input an industry and a city, output a ranked list of real businesses with the right person to contact, then send the first email and LinkedIn DM and follow up. Deliverables:
1. Link to the agent (GitHub) with short run instructions, no keys in the repo
2. Demo video, max 2 minutes, showing it sending an email and a LinkedIn DM (to our own inbox and a friend's LinkedIn, never to the businesses)
3. Google Sheet of 50 businesses with the brief's columns, ranked call-first to call-last
4. Write-up, max 2 pages: how it works, how it was checked, outreach, numbers (time, cost, expected replies), what's left

Grading signals from the brief: they care most about the agent (someone else must rerun it Monday for a new industry with zero questions), and "one invented name hurts more than ten missing ones."

## Decisions made

- Industry: Repair and Servicing, Delhi NCR first (Human Archive has confirmed ops in Delhi NCR with a Gurgaon base; Hyderabad is unconfirmed).
- Target owner-operated sites where one person can say yes: franchise outlets, OEM dealer and authorised service centres, mid-size refurbishers, multi-site repair chains. Skip gig platforms (Urban Company, Pronto, Snabbit declined Human Archive per public reporting).
- Industry lives in a YAML config. No industry-specific code.
- Verification is decided by plain code, not the model: a person is verified only if their full name appears on two different domains the agent retrieved; off the company's own site the same text must also mention the company. Unchecked names never reach the contact column.
- Every field stores its source (URL, method, timestamp).
- Outreach must address worker consent and pay up front (a Gurugram factory head-cam consent story ran in Scroll, May 2026).
- WhatsApp only after a prospect replies (Meta requires opt-in). No cold calls by the agent.
- Research runs on free APIs (7 Dec): web search in code (Tavily, else DuckDuckGo), then an open model on Groq's free tier extracts facts through an OpenAI-compatible API. Replaces the Claude web search tool. Search results the agent retrieved are the verifier's evidence.
- Email via Brevo transactional API (not Gmail); bounces and unsubscribes from Brevo events stop follow-ups; `mark-replied` stops a sequence by hand.
- Everything runs on Render's free web service (7 Dec). Run folders persist in a private Supabase Storage bucket (`agent/store.py`): each command pulls its run first and saves changes after. Render cron is paid, so a GitHub Actions workflow triggers the daily follow-up via `POST /jobs`. Web sends use only the test recipients in Render's env.
- Writing rules for all text: no em-dashes, no filler, no pitch framing.

## Status

- Phase 00 done: config, provenance schema, Google Places (New) discovery, grouping listings into companies (by website domain or phone, never by name alone; website-builder subdomains kept separate; OEM domains split per operator), scoring, CSV and Sheets output with formula-injection escaping, retries, raw results saved per query.
- Phase 01 done: safe page fetcher (public addresses only, every redirect hop checked), web search in code (Tavily, else DuckDuckGo) plus extraction by an open model on Groq, two-source verification gate, ownership-aware re-ranking, final 50, per-company cache.
- 16 offline tests pass (fake API responses). Bandit clean.
- NOT yet run against the live APIs. First live run is the real check. Things to confirm on that run:
  - Places API (New) Text Search field mask and pageToken work as written
  - Groq model id in config (`openai/gpt-oss-120b`; llama-3.3-70b-versatile was retired) is served, and the free-tier daily token limit covers the run (cache resumes if not)
  - DuckDuckGo search is not rate-limited at concurrency 2 (set TAVILY_API_KEY if it is)

## Setup and run

```bash
pip install -r requirements-dev.txt
cp .env.example .env   # fill GOOGLE_PLACES_API_KEY, LLM_API_KEY (Groq); TAVILY_API_KEY, SHEET_ID + service account optional
python -m pytest -q
python -m agent.run discover --industry industries/repair_servicing.yaml --city delhi_ncr --max-queries 3
python -m agent.run discover --industry industries/repair_servicing.yaml --city delhi_ncr
python -m agent.run enrich --industry industries/repair_servicing.yaml --run data/runs/<run_id> --top 5
python -m agent.run enrich --industry industries/repair_servicing.yaml --run data/runs/<run_id>
```

## Next: Phase 02 (outreach)

Build `agent/outreach.py` and a `send` and `followup` command in `agent/run.py`:

1. Drafting: one opening email (subject + about 5 lines) and one LinkedIn DM (under 300 characters for a connection note) per company in final.json.
   - Write messages only from verified structured fields (company name, sub-type, tasks, contact title/name if verified, site count). Never pass raw website text into drafting (prompt-injection guard).
   - Each message covers: who Human Archive is (YC-backed, records first-person video of skilled hand work to train robots), what a visit is (1 to 2 days, workers wear a small cap camera during normal work), that the business is paid per recorded hour, how worker consent works (each worker agrees; faces blurred), and a simple ask (a 10-minute call or a one-day trial this week). Plain language, no hype.
   - Templates in the industry YAML with a Claude call allowed only to fill one personalised line from structured fields. Store the result in `opening_message` and the sheet column.
2. Sending: a `--test-recipient` flag is required. All sends go to that address/profile, never to the business. Refuse to run without it.
   - Email: Gmail API (OAuth desktop flow, token.json gitignored) or SMTP with an app password. Send from an existing warmed inbox. Add a plain unsubscribe line. Log message id per company.
   - LinkedIn: Unipile API (send invitation with note, or message if connected) to the test profile only. Keep volume tiny and state the ToS risk in the write-up.
3. Follow-up: day 0 email + LinkedIn, day 3 short email, day 7 final email, then stop. Stop early on any reply (check Gmail thread for a reply via the API), on a bounce, or on an opt-out. Store state in `<run>/outreach_state.json`. A `followup` command sends whatever is due today, so it can run from cron.
4. Tests: offline, with fake Gmail and Unipile clients; assert nothing can be sent without `--test-recipient`, and that a reply stops the sequence.

After Phase 02: run end to end, hand-check rows (set checked_by_human / edited_by_hand), push to the Google Sheet, record the 2-minute demo, write the 2-page write-up from run_log.json numbers, push to GitHub (no .env, no tokens), submit.

