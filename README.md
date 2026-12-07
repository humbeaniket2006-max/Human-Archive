# Human Archive BD agent

Give it an industry and a city. It finds real businesses where skilled hands-on work happens, ranks them, finds the person who can say yes, writes the first email and LinkedIn DM, sends them, and follows up.

Every value in the output carries its source (URL, method, timestamp). A person is only marked verified when two independent sources agree. Anything else is kept as "unverified" with a reason, never guessed.

## Status

| Phase | Step | State |
|---|---|---|
| 00 | Config, row schema with provenance, Google Places discovery, grouping sites into companies, first ranking, CSV / Sheet output | done |
| 01 | Website fetch, web search in code, open-model extraction (Groq), decision-maker search, two-source verification gate, re-rank, final 50 | done |
| 02 | Opening email and DM, sending (Brevo email, Unipile LinkedIn), follow-ups that stop on reply, bounce or opt-out | next |

## Project layout

```
agent/                  the package
  run.py                CLI entry point: python -m agent.run <command>
  discover.py           step 1: Google Places search, group listings into companies
  score.py              ranking
  fetch.py              safe page fetcher (public addresses only)
  search.py             web search run by our code (Tavily or DuckDuckGo)
  llm.py                OpenAI-compatible chat call (Groq by default)
  enrich.py             step 2: research, decision-maker search, re-rank
  verify.py             two-source verification gate (plain code, not the model)
  output.py             JSON, CSV and Google Sheet output
  schema.py             row schema with provenance on every field
  web.py                HTTP API and dashboard for hosting (Render)
  static/               dashboard page (HTML, CSS, JS)
  store.py              run folders in Supabase Storage (survive Render restarts)
  outreach.py           step 3: messages, follow-up schedule, stop rules
  brevo.py / unipile.py email (Brevo) and LinkedIn (Unipile v2) clients
industries/             one YAML per industry; no industry-specific code
tests/                  offline tests with fake API clients
docs/HANDOFF.md         spec, decisions and phase plan
data/runs/              run output (gitignored)
render.yaml             Render Blueprint (free web service)
```

## Setup

1. Python 3.11+ (3.13 used in development, see `.python-version`).
2. `python -m venv .venv && source .venv/bin/activate`
3. `pip install -r requirements-dev.txt` (runtime deps plus pytest)
3. Copy `.env.example` to `.env` and fill in:
   - `GOOGLE_PLACES_API_KEY`: Google Cloud console, enable "Places API (New)", create an API key.
   - `LLM_API_KEY`: a free Groq key from console.groq.com. Step 2 sends search results to the model to extract facts.
     Any OpenAI-compatible API works: set `LLM_BASE_URL` and `LLM_MODEL` (Gemini free tier, OpenRouter free models,
     or a local Ollama at `http://localhost:11434/v1` with no key).
   - `TAVILY_API_KEY` (optional): free Tavily key for search. Without it the agent searches DuckDuckGo, no key needed.
   - `SHEET_ID` and `GOOGLE_SERVICE_ACCOUNT_JSON` (optional): to write results to a Google Sheet. Share the sheet with the service account's email as Editor.

## Run

```bash
# quick test: 3 searches only
python -m agent.run discover --industry industries/repair_servicing.yaml --city delhi_ncr --max-queries 3

# full run
python -m agent.run discover --industry industries/repair_servicing.yaml --city delhi_ncr

# rerun ranking without calling the API again
python -m agent.run discover --industry industries/repair_servicing.yaml --city delhi_ncr \
  --from-cache data/runs/<run_id>/discovered.json
```

Step 2, research and verification (uses the run folder printed by step 1):

```bash
# quick test on the top 5
python -m agent.run enrich --industry industries/repair_servicing.yaml --run data/runs/<run_id> --top 5

# full: researches llm.enrich_top companies, keeps final_count
python -m agent.run enrich --industry industries/repair_servicing.yaml --run data/runs/<run_id>
```

Research results are cached per company in `<run>/cache/`, so a stopped run resumes where it left off.

Output goes to `data/runs/<industry>_<city>_<timestamp>/`:
- `discovered.json`: every company with all its sites and the source of every field
- `discovered.csv`: the sheet columns from the brief, plus verification status and score
- `run_log.json`: API calls, counts filtered out at each step, tokens, searches, run time, cost if prices are set in the config
- `enriched.json`, `final.json`, `final.csv`: after step 2; `final.csv` is the 50-row sheet

## How verification works (step 2)

The agent searches the web in code and fetches the company site. The model reads that material and suggests people.
Plain code then decides, using only what the agent itself retrieved (pages it fetched and search results it got back).
The model's own text is never evidence.

- A person is **verified** only if their full name (first and last) appears on **two different domains**. On the company's own
  site the name alone counts; anywhere else the same text must also mention the company, so a namesake does not count.
- A LinkedIn URL is kept only if the search tool actually returned it.
- An email is kept only if it is printed on a fetched page (company domain or the owner's webmail). No guessed patterns.
- If no name passes, the row shows the role ("Owner (name not verified)") and the business inbox or phone, and the
  rejected candidates are listed in the verification note. An unchecked name never reaches the contact column.
- Website text is passed to the model inside `<website_text>` tags as data, and pages are fetched only from public
  addresses (localhost and private networks are blocked on every redirect hop).

## New industry

Copy `industries/repair_servicing.yaml` to a new file and change:
- `sub_types`: what to search for, and the hands-on tasks for each
- `cities`: areas with a centre point and radius
- `decision_maker_titles`, `workers_per_site_default`, `skill_by_sub_type`
- `exclude_names`: businesses never to target

No code changes are needed.

## How ranking works (Phase 00)

Each company gets five scores from 0 to 1, weighted in the config:

| Part | Meaning |
|---|---|
| scale | estimated hands-on workers across all sites found |
| skill | how skilled the work is for that sub-type |
| decision_speed | owner-operated and franchise outlets decide fastest; corporate is slowest (filled in Phase 01, "unknown" until then) |
| density | distance from the ops base; one crew can cover nearby sites in a day |
| evidence | Google review count, a sign the business is real and active |

Filters before ranking: closed listings, fewer than `min_reviews` reviews, and names in `exclude_names`.

## Tests

```bash
python -m pytest
```
Tests use fake API responses and spend no credits.

## Hosting on Render (free plan)

`render.yaml` defines one free web service. In the Render dashboard: New > Blueprint > pick this repo, then fill the
secrets it asks for. Upload the Google service account key as a Secret File named `service_account.json`.
`ADMIN_TOKEN` is generated by Render; copy it from the service's Environment tab.

Every route except `/healthz` needs `Authorization: Bearer $ADMIN_TOKEN`.

```bash
URL=https://<your-service>.onrender.com
curl $URL/healthz
curl -H "Authorization: Bearer $ADMIN_TOKEN" $URL/api/runs              # industries, runs, jobs
curl -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"cmd":"discover","industry":"repair_servicing.yaml","city":"delhi_ncr","max_queries":3}' $URL/jobs
curl -H "Authorization: Bearer $ADMIN_TOKEN" $URL/jobs/<job_id>          # status and log
curl -H "Authorization: Bearer $ADMIN_TOKEN" -O $URL/runs/<run_id>/final.csv
```

Dashboard: open `$URL/` in a browser and paste `ADMIN_TOKEN` (kept in that tab only). It lists runs, shows the
companies and drafts, the outreach state, starts jobs and shows their live log. The page itself holds no data; it
calls the API below with the token.

Jobs (`POST /jobs`, JSON body; `run` is a run id from `/api/runs`):

| cmd | fields |
|---|---|
| discover | industry, city, max_queries |
| enrich | industry, run, top |
| draft | industry, run |
| send | industry, channel (email, linkedin, both), run, limit (1 to 5), today, dry_run |
| followup | industry, run, today, dry_run |
| mark-replied | run, company |
| sheet | run, tab |
| preflight | none |

`send` and `followup` always use `EMAIL_TEST_RECIPIENT` / `LINKEDIN_TEST_RECIPIENT` from Render's env. Recipients in
the request are ignored.

Storage: with `SUPABASE_URL` and `SUPABASE_SECRET_KEY` set, run folders are kept in a private Supabase Storage bucket
(`SUPABASE_BUCKET`, default `ha-bd-runs`, created on first use). Every command pulls its run folder before it starts
and saves changed files after it ends, also when it fails, so the enrich cache and outreach state survive restarts.
Use a secret key (`sb_secret_...`, Project Settings > API Keys); it bypasses row-level security, so keep it server-side.

Daily follow-ups: `.github/workflows/followup.yml` calls the `followup` job at 10:00 IST. Set the repository secret
`ADMIN_TOKEN` and the variable `FOLLOWUP_RUN` (a run id). A manual run defaults to a dry run.

Free plan limits: the service sleeps after 15 minutes without traffic (a running job stops), and the disk is wiped on
each deploy or restart (Supabase Storage covers that). Jobs run in the request process, so keep-alive below matters
for long enrich runs. Set `DATA_DIR` to change where run folders are written locally.

Keep-alive: `.github/workflows/keep-alive.yml` pings `/healthz` every 10 minutes so the free instance does not sleep
mid-job. Set a repository variable `RENDER_URL` if the service URL differs from `https://ha-bd-agent.onrender.com`.
One always-on free service uses about 744 of the 750 free instance hours a month.
