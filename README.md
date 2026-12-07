# Human Archive BD agent

Give it an industry and a city. It finds real businesses where skilled hands-on work happens, ranks them, finds the person who can say yes, writes the first email and LinkedIn note, sends them to test recipients, and follows up on day 3 and day 7.

Every value in the output carries its source (URL, method, timestamp). A person is only marked verified when two independent sources agree. Anything else stays "unverified" with a reason, never guessed.

Built for the Human Archive BD Intern Assessment. Submitted run: Repair and Servicing, Delhi NCR.

## Pipeline

| Step | Command | What it does | Services |
|---|---|---|---|
| 0 | `preflight` | Checks env vars (names only) and pings each service once | all |
| 1 | `discover` | Google Places search per sub-type and area, groups listings into companies, filters and ranks them | Google Places API (New) |
| 1b | `clean` | Re-applies the filter rules to an existing run and re-ranks it, no API calls | none |
| 2 | `enrich` | Reads each company's site, searches the web, finds the decision-maker, verifies them in code, picks the final list | Tavily (or DuckDuckGo), any OpenAI-compatible model (Groq by default) |
| 3a | `draft` | Writes and checks the opening email and LinkedIn note from verified fields only | model |
| 3b | `send` | Sends the opening message to the **test recipient only** | Brevo (email), Unipile v2 (LinkedIn) |
| 3c | `followup` | Sends follow-ups due today; stops on reply, bounce or unsubscribe | Brevo |
| 3d | `mark-replied` | Stops a company's sequence by hand | none |
| out | `sheet` | Pushes a run's final rows to a named Google Sheet tab | Google Sheets API |

## Setup

1. Python 3.11+ (3.13 used in development, see `.python-version`).
2. `python -m venv .venv && source .venv/bin/activate`
3. `pip install -r requirements-dev.txt` (runtime dependencies plus pytest)
4. Copy `.env.example` to `.env` and fill in what you need. Each key's purpose is commented in that file:
   - **Discover:** `GOOGLE_PLACES_API_KEY` (Google Cloud, enable "Places API (New)").
   - **Enrich:** `LLM_API_KEY` (free Groq key; any OpenAI-compatible API works through `LLM_BASE_URL` and `LLM_MODEL`). `TAVILY_API_KEY` is optional; without it the agent searches DuckDuckGo.
   - **Sheet (optional):** `SHEET_ID` and `GOOGLE_SERVICE_ACCOUNT_JSON`. Share the sheet with the service account's email as Editor.
   - **Send:** `BREVO_API_KEY`, `BREVO_SENDER_EMAIL`, `BREVO_SENDER_NAME`, `REPLY_TO_EMAIL`; `UNIPILE_API_KEY`, `UNIPILE_BASE_URL`, `UNIPILE_ACCOUNT_ID`.
   - **Test recipients:** `EMAIL_TEST_RECIPIENT`, `LINKEDIN_TEST_RECIPIENT`. Sends go only to these.
5. `python -m agent.run preflight`

## Run a new industry or city (no code changes)

1. Copy `industries/repair_servicing.yaml` to `industries/<your_industry>.yaml`.
2. Change `sub_types` (search terms and hands-on tasks), `cities` (areas with a centre point and radius), `decision_maker_titles`, `workers_per_site_default`, `skill_by_sub_type`, `exclude_names` and, if needed, `operator_domains`.
3. Run the commands below with `--industry industries/<your_industry>.yaml --city <city_id>`.

## Commands

```bash
IND=industries/repair_servicing.yaml

# 1. discover (quick test with 3 searches, then full)
python -m agent.run discover --industry $IND --city delhi_ncr --max-queries 3
python -m agent.run discover --industry $IND --city delhi_ncr
RUN=data/runs/<run_id printed above>

# 1b. optional: re-apply filters to an existing run (no API calls)
python -m agent.run clean --industry $IND --run $RUN

# 2. research and verify (quick test on 5, then the default top 80)
python -m agent.run enrich --industry $IND --run $RUN --top 5
python -m agent.run enrich --industry $IND --run $RUN

# 3. draft, then send to your test recipient (dry run first)
python -m agent.run draft --industry $IND --run $RUN
python -m agent.run send --industry $IND --run $RUN --channel email --test-recipient you@example.com --dry-run
python -m agent.run send --industry $IND --run $RUN --channel both \
  --test-email you@example.com --test-linkedin https://www.linkedin.com/in/<test-profile>

# follow-ups due today (cron-friendly), or stop a sequence by hand
python -m agent.run followup --industry $IND --run $RUN --test-recipient you@example.com --dry-run
python -m agent.run mark-replied --run $RUN --company "<company name>"

# push the final list to a Sheet tab
python -m agent.run sheet --run $RUN --tab "Final 50"
```

Research is cached per company in `<run>/cache/`, so a stopped enrich resumes where it left off.

## Output

Each run writes to `data/runs/<industry>_<city>_<timestamp>/`:

- `discovered.json` / `discovered.csv`: every company kept, with all its sites and the source of every field
- `removed_rows.csv`: every listing dropped by the filters, with the reason
- `enriched.json`, `final.json`, `final.csv`: after enrich; `final.csv` is the ranked list with the brief's columns
- `outreach_state.json`: every send, the day 3 and day 7 schedule, and why a sequence stopped
- `run_log.json`: API calls, searches, tokens, filter counts, run time, and cost if prices are set in the config

## How ranking works

Discover drops closed listings, listings under `min_reviews` reviews, names in `exclude_names` (platforms that declined, training institutes, doorstep-only services, cyber cafes), keyword-stuffed listing names, and merges listings that share a website or phone. It never groups by name alone, so two unrelated shops called "Sai Mobile" stay separate.

Each company then gets five scores from 0 to 1, weighted in the config:

| Part | Meaning |
|---|---|
| scale | estimated hands-on workers across all sites found |
| skill | how skilled the work is for that sub-type |
| decision_speed | owner-operated, franchise and dealer outlets decide fastest; head office is slowest (set by enrich) |
| density | distance from the ops base; one crew can cover nearby sites in a day |
| evidence | Google review count, a sign the business is real and active |

Then:
- The top `per_sub_type_quota` (20) of each sub-type are kept first, and the rest of `keep_top` (120) is filled by score.
- Listings whose only website is Instagram score 15% lower.
- Names that imitate a brand's service centre rank below independent shops unless the site is on an authorised operator domain, and are marked "brand-named, authorisation unverified".

## How verification works

The agent searches the web in code and fetches the company site. The model reads that material and suggests people. Plain code then decides, using only what the agent itself retrieved. The model's own text is never evidence.

- A person is **verified** only if their full name (first and last) appears on **two different domains**. On the company's own site the name alone counts; anywhere else the same text must also mention the company, so a namesake does not count.
- A LinkedIn URL is kept only if the search actually returned it.
- An email is kept only if it is printed on a fetched page (company domain or the owner's webmail). No guessed patterns.
- If no name passes, the row shows the role ("Owner (name not verified)") with the business inbox or phone, and the rejected candidates are listed in the verification note.
- Website text goes to the model inside `<website_text>` tags as data. Drafts are built from verified fields only, never raw website text.
- Pages are fetched only from public addresses; localhost and private networks are blocked on every redirect hop.

## Outreach safety

- `send` and `followup` refuse to run without a test recipient, and the recipient must match `EMAIL_TEST_RECIPIENT` / `LINKEDIN_TEST_RECIPIENT`. Nothing is ever sent to a business.
- Follow-ups go on day 3 and day 7 in the same email thread, then stop. A reply (`mark-replied`), a bounce or an unsubscribe reported by Brevo stops the sequence early.
- Every email carries an unsubscribe line. LinkedIn notes stay under 300 characters.

## Known limits of the submitted run

- The Google Places daily quota (`SearchTextRequest per day`) stopped the full discover after 15 of 75 searches. Searches run sub-type by sub-type with mobile repair first, so the submitted list is mobile and electronics repair only. With the quota raised, the same command covers all six sub-types (20 each). Next fix: run searches round-robin across sub-types so a capped run still covers all of them.
- Small repair shops rarely publish an owner's name on two sites, so many rows show a role instead of a name. That is the verification rule working as intended.

## Tests

```bash
python -m pytest
```

Tests use fake API clients and spend no credits.

## Hosting on Render (free plan)

`render.yaml` defines one free web service. In the Render dashboard: New > Blueprint > pick this repo, then fill the secrets it asks for. Upload the Google service account key as a Secret File named `service_account.json`. `ADMIN_TOKEN` is generated by Render; copy it from the service's Environment tab.

Dashboard: open `https://<your-service>.onrender.com/` and paste `ADMIN_TOKEN` (kept in that browser tab only). It lists runs, shows companies and drafts, shows outreach state, starts jobs and streams their log. The page holds no data; every API call needs the token. Only `/healthz` is open.

```bash
URL=https://<your-service>.onrender.com
curl $URL/healthz
curl -H "Authorization: Bearer $ADMIN_TOKEN" $URL/api/runs              # industries, runs, jobs
curl -H "Authorization: Bearer $ADMIN_TOKEN" -H "Content-Type: application/json" \
  -d '{"cmd":"discover","industry":"repair_servicing.yaml","city":"delhi_ncr","max_queries":3}' $URL/jobs
curl -H "Authorization: Bearer $ADMIN_TOKEN" $URL/jobs/<job_id>          # status and log
curl -H "Authorization: Bearer $ADMIN_TOKEN" -O $URL/runs/<run_id>/final.csv
```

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

On Render, `send` and `followup` always use the test recipients from Render's environment; recipients in the request are ignored.

**Storage:** with `SUPABASE_URL` and `SUPABASE_SECRET_KEY` set, run folders are kept in a private Supabase Storage bucket (`SUPABASE_BUCKET`, default `ha-bd-runs`), so the enrich cache and outreach state survive restarts. Use a secret key (`sb_secret_...`) and keep it server-side.

**Scheduled jobs:** `.github/workflows/followup.yml` calls `followup` daily at 10:00 IST (set the repository secret `ADMIN_TOKEN` and the variable `FOLLOWUP_RUN`; a manual run defaults to a dry run). `.github/workflows/keep-alive.yml` pings `/healthz` every 10 minutes so the free instance does not sleep mid-job; set `RENDER_URL` if your URL differs.

**Free plan limits:** the service sleeps after 15 minutes without traffic, and the disk is wiped on each deploy or restart (Supabase Storage covers that).

## Project layout

```
agent/
  run.py         CLI: python -m agent.run <command>
  discover.py    Google Places search, grouping, filters
  clean.py       re-apply filters to an existing run, write removed_rows.csv
  score.py       ranking
  fetch.py       safe page fetcher (public addresses only)
  search.py      web search in code (Tavily or DuckDuckGo)
  llm.py         OpenAI-compatible chat call (Groq by default)
  enrich.py      research, decision-maker search, re-rank
  verify.py      two-source verification gate (plain code)
  outreach.py    drafts, follow-up schedule, stop rules
  brevo.py       email client
  unipile.py     LinkedIn client (Unipile v2)
  output.py      JSON, CSV and Google Sheet output
  schema.py      row schema with provenance on every field
  preflight.py   env and service checks
  store.py       run folders in Supabase Storage
  web.py         HTTP API and dashboard
  static/        dashboard page
industries/      one YAML per industry
tests/           offline tests with fake API clients
docs/HANDOFF.md  spec, decisions and phase plan
render.yaml      Render Blueprint
```
