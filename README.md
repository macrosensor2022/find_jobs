# JobTracker — Full-Time New Grad Job Command Center

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.9+-blue.svg" alt="Python">
  <img src="https://img.shields.io/badge/Flask-3.0-green.svg" alt="Flask">
  <img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License">
</p>

A personal, OPT-oriented job-search **command center** for **full-time new-grad /
early-career** Data Engineering, Analytics and BI roles. Internship and co-op
titles are hard-dropped by default.

Open **Today** every morning to answer one question: *"What should I apply to
today?"*

Repo: [macrosensor2022/find_jobs](https://github.com/macrosensor2022/find_jobs) ·
Architecture notes: [docs/ARCHITECTURE_AUDIT.md](docs/ARCHITECTURE_AUDIT.md)

---

## What it does

Every **7 hours** it scrapes a set of job sources, normalizes and de-duplicates
the results, scores each posting against your profile, and ranks what is worth
your time today. The Today page says when that last happened and when it
happens next, so you never have to guess whether the site is current.

It optimizes for **legitimate, fresh, relevant, actionable** jobs — not job
count. A run that stores 2,000 mostly-stale listings is worse than one that
stores 80 you could actually apply to.

### Rules the system holds itself to

- **Never invent a job, company, contact, apply URL, or posting date.** Unknown
  is stored and displayed as unknown.
- **Freshness is measured against the source posting date**, computed against
  *now*. Re-discovering a 45-day-old posting does not make it new — it updates
  `last_seen` and nothing else.
- **Apply is only enabled for a link we fetched and read.** Blocked, redirected,
  unreachable and unchecked links all say so plainly and stay disabled.
- **A source that cannot run says why.** Missing API key, switched off, or
  failing — never "succeeded with 0 jobs".
- **Sponsorship status is evidence-backed** (green / yellow / red / unknown).
  No evidence means `unknown`. A bare "we do not sponsor" is not an OPT
  refusal — post-completion OPT needs no sponsorship — so it stays a question
  for the recruiter, not a verdict.
- **Eligibility gates the band, never the score.** A hard failure lands in
  SKIP with the quoted reason; anything unknown holds the job at REVIEW.
- **A metered API call is counted before it is sent.** Unknown usage is not
  permission to spend.

---

## Architecture

```
Sources ──► JobScraperManager ──► normalize ──► filter/score ──► dedupe ──► SQLite
                    │                                                        │
              per-source isolation                                           ▼
              (one failure never                                    services/ranking
               stops the run)                            match · opportunity · quality
                                                          priority · role family
                                                        skill gaps · industry · golden
                                                                             │
                                                                             ▼
                                                          verification ──► Flask API
                                                                             │
                                                                             ▼
                                Today · Jobs · Applications · Insights · Scraper · Founders
```

| Layer | Technology |
|-------|------------|
| Backend | Python 3.9+, Flask 3.0, SQLAlchemy |
| Frontend | HTML5, CSS3, vanilla JavaScript |
| Database | SQLite (WAL mode; PostgreSQL-ready) |
| Scraping | Requests, BeautifulSoup4, Selenium (NUWorks only) |
| Scheduling | APScheduler, with a timer-thread fallback |

Key modules:

| Path | Responsibility |
|------|----------------|
| `services/ranking.py` | The single scoring entry point (`score_job` → `apply_to_model`) |
| `services/rescore.py` | The single rescoring path — CLI, startup and scheduler share it |
| `services/briefing.py` | Today ranking, realistic-apply filters, source health |
| `services/freshness.py` | Posting-age buckets; never invents a posting date |
| `services/maintenance.py` | Recomputes derived freshness columns against *now* |
| `services/source_health.py` | Which sources can run, and why the others cannot |
| `services/verification.py` | Apply-URL checks: verified / dead / blocked / redirected |
| `services/lifecycle.py` | Derived job status: ACTIVE / CLOSED / STALE / NEEDS_VERIFICATION |
| `services/priority.py` | The five priority bands and the confidence-aware blend |
| `services/dashboard.py` | Today's read model: priority sections, family / freshness / lifecycle counts |
| `services/discovery.py` | Rotating family × industry × location query plan; every family, every run |
| `services/enrichment.py` | Fetches full descriptions from Greenhouse / Lever / Ashby / SmartRecruiters / Workday / Oracle |
| `services/eligibility.py` | `failed` / `needs_review` / `ready` verdict: authorization, OPT, STEM OPT, timing, experience, link |
| `services/posting_facts.py` | One extractor for cohort, degree, graduation / start windows, work arrangement, authorization wording |
| `services/shortlist.py` | Today's actionable shortlist (read-only, classified before ranked) |
| `services/apply_link.py` | Verifies the employer destination behind the Apply button |
| `services/changes.py` | Records material changes to a stored requisition |
| `services/api_quota.py` | Persistent per-provider call quotas for Adzuna / JSearch |
| `services/role_family.py` | Classifies postings into the seven career families |
| `services/refresh.py` | "Is the site current?" — last / next refresh, per-source outcome, pool counts |
| `backend/scrape_state.py` | One process-wide scrape slot, shared by UI and scheduler |
| `backend/founder_contacts.py` | Founder Contacts page + API (reads JobHunt exports) |

---

## Requirements

- Python 3.9 or newer (developed on 3.13)
- pip
- Chrome or Brave — **only** if you enable NUWorks
- No API keys required to get started

---

## Installation

### Windows (PowerShell)

```powershell
cd "D:\find_jobs"
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
copy .env.example .env      # optional — the app runs without it
python run.py
```

> If `Activate.ps1` is blocked, run
> `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` first.

### macOS / Linux

```bash
cd find_jobs
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python run.py
```

Then open **http://localhost:8080**.

The database is created automatically at `instance/jobs.db` on first run;
schema migrations and derived-field backfills run at startup and are idempotent.

---

## Configuration

Everything is optional. `.env.example` documents the settings meant for users;
`config/settings.py` holds the rest (scoring weights, thresholds, tuning).

**Precedence, applied per setting:**

```
explicit environment variable  >  preference saved in the app  >  code default
```

A value set in `.env` always wins. Anything left unset stays editable in the UI
and is stored in the database. (Before this rule existed, the `schedule`
preference was seeded once on first run and then silently overrode `.env`
forever, so editing `SCHEDULE_ENABLED` did nothing.)

### Job age policy

All ages are measured against the **source posting date**, never against scrape
or rediscovery time.

| Setting | Default | Meaning |
|---------|---------|---------|
| `MAX_JOB_AGE_DAYS` | 30 | Past this, a stored posting is treated as expired |
| `TODAY_MAX_AGE_DAYS` | 14 | Today only recommends postings younger than this |
| `WATCH_MAX_AGE_DAYS` | 21 | Still worth watching, not a Today headline |
| `SCRAPE_MAX_AGE_DAYS` | 14 | Sources drop older listings at ingest |

### Sources

| Source | Type | Key needed | Default |
|--------|------|------------|---------|
| GitHub New Grad (SimplifyJobs) | JSON feed | No | on |
| GitHub Internships | JSON feed | No | **off** |
| Company ATS (Greenhouse / Lever / Ashby) | API | No | on (every board slug is checked — `scripts/verify_ats_boards.py`) |
| Workday career sites | API (inside the ATS source) | No | on (`WORKDAY_BOARDS`, each tenant verified live) |
| RemoteOK / Remotive / Arbeitnow | API | No | on |
| The Muse | API | No | **unavailable** (public API retired 2026-12; reports Disabled) |
| Adzuna | API | `ADZUNA_APP_ID` + `ADZUNA_APP_KEY` + quota | on if keyed and quota set |
| JSearch (RapidAPI) | API | `JSEARCH_API_KEY` + quota | on if keyed and quota set |
| Foorilla | Public hiring pages | No | on |
| Freehire | Public API (keyless) | No | on |
| LinkedIn | Web | No | **off** (slow) |
| NUWorks (Northeastern) | Web + Duo 2FA | credentials | **off** |

**Foorilla** reads the public hiring pages at `foorilla.com/hiring/jobs/`,
which `robots.txt` allows. Its documented REST API and its CSV/JSON export both
require a **paid PRO+ API key**, which this project does not have, so two
limitations are unavoidable and are handled honestly rather than papered over:

* The employer name is redacted for anonymous visitors (`@ E...`). Foorilla
  jobs are therefore stored with the company **unknown** — never reconstructed
  from the URL slug. They are excluded from "Companies actively hiring" for the
  same reason, and deduplication falls back to the posting URL so two different
  employers hiring the same title never collapse into one row.
* Anonymous depth stops at 50 listings (page 2 is "Continue browsing with
  PRO" since 2026-12), roughly the last four to five hours of intake, so a
  7-hour refresh can miss some listings in between.
* Foorilla challenges a browser User-Agent that runs no JavaScript (HTTP
  403), so the scraper identifies itself as `JobTracker/1.0` instead.

Its list shows "3h ago", which is *Foorilla's* discovery time, not the
employer's posting date. Only the detail page's `Published:` date becomes
`date_posted`, tagged `foorilla_published`.

**Freehire** (`freehire.me/api/v1/jobs/search`, MIT-licensed, keyless) is a
*discovery* source. It is queried once per discovery term (the seven-family
rotation, so seven requests per scheduled run), for US titles, excluding only
postings it explicitly classifies as internship / part-time / contract /
fellowship — unclassified types and unknown sponsorship are kept. Each row
keeps Freehire's record id (`external_id`), the upstream board and its id, and
the employer's own URL with Freehire's `utm_source` removed. Rows Freehire
relayed from other job boards are skipped, because their link is not the
employer's.

* Search returns a description *preview*, so description enrichment reads the
  full posting from the employer ATS — through the apply URL, or, for an
  employer career site fronting Greenhouse / Lever / Ashby, through the
  upstream board id. Only a fetch through the apply URL itself marks that URL
  verified; Apply otherwise waits for the link check.
* `created_at` is when Freehire first recorded the listing. It is stored as
  `source_first_seen_at` and never feeds freshness. `posted_at` becomes
  `date_posted` (`freehire_posted`) only when it is no later than Freehire's
  first sighting and not flagged as fake freshness; Freehire's docs warn some
  boards restate it on every crawl. A relayed date can fill an unknown one but
  never moves a known date newer.
* Freehire's own LLM labels (seniority, visa sponsorship, experience, salary)
  are not used as evidence; the tracker's detectors read the posting text.

**Workday and Oracle** postings are read from the employer's own record:
the posting date is Workday's `startDate` / Oracle's `ExternalPostedStartDate`,
the requisition id and closing date come from the same record, and the apply
URL is the one the record publishes — never assembled from parts. Greenhouse's
posting date is `first_published`; `updated_at` (an employer re-saving its
board) never makes a job look new.

Toggle any of them with `ENABLE_<SOURCE>=false` (NUWorks uses the single
`NUWORKS_ENABLED` switch). A source that is off, or whose
key is missing, appears on the Scraper and Insights pages as **Disabled** with
the reason — it never reports a misleading "0 jobs".

### Metered APIs (Adzuna, JSearch)

Usage is stored in the database (one row per provider per UTC day) and
survives restarts. Every request — retries and failures included — is counted
*before* it is sent, so usage can over-count but never under-count.

```env
ADZUNA_QUOTA_TOTAL=        # required: lifetime allowance (trial)
ADZUNA_QUOTA_DAILY=
JSEARCH_QUOTA_DAILY=       # required: DAILY, CYCLE and RESET_DAY
JSEARCH_QUOTA_CYCLE=
JSEARCH_QUOTA_RESET_DAY=   # day of month the billing cycle restarts (UTC)
*_QUOTA_USED_BEFORE=0      # calls spent before tracking began (applied once)
*_MANUAL_RUN_CALLS=1       # per-run cap when you start a run yourself
SCHEDULE_EXCLUDED_SOURCES= # e.g. adzuna,jsearch — manual runs only
```

With required limits unset the provider sends **nothing** and the Sources page
says *Quota not configured*; an exhausted limit or an HTTP 429 says *Quota
reached*. A 401/403/429 stops the run's remaining calls and names the variable
to check. Keyword search matches words anywhere in an ad, so these results
also have to pass the title-relevance gate.

### Scoring

```
FINAL = (0.70 x candidate_match + 0.30 x opportunity) x quality_multiplier
```

Four scores are kept deliberately separate:

| Score | Question it answers |
|-------|---------------------|
| `candidate_match_score` | How well do I fit this posting? |
| `opportunity_score` | How attractive is it (freshness, company, competition)? |
| `hidden_role_score` | Would I have missed it — a fitting role under an unobvious title? |
| `discovery_score` | How hard was it to find? (takes no fit input at all) |

`final_score` blends only match, opportunity and quality. Hidden-role and
discovery reach the ranking only as small capped bonuses, and only for jobs
that already fit (match ≥ 55).

Every job lands in one of five bands — **APPLY NOW**, **HIGH PRIORITY**,
**REVIEW**, **LOW PRIORITY**, **SKIP**. A posting whose description was too thin
to check is *provisional* and always shows as **REVIEW**: neither "apply" nor
"skip" is claimed without evidence. Its numeric score still orders the list.
The same clamp applies to postings outside the US.

**Eligibility** runs inside scoring and gates the band and the Apply button
without moving any score:

| Verdict | Effect | Examples |
|---------|--------|----------|
| `failed` | Band becomes **SKIP**, with the failure and its evidence quoted | Citizenship / clearance / export control required; sponsorship refused "now or in the future"; explicit OPT / STEM OPT / I-983 refusal; a dated start before `EARLIEST_START_DATE` (June 2027); explicitly not full-time; dead link |
| `needs_review` | Held at **REVIEW** | Sponsorship not stated; a bare "we do not sponsor"; no graduation window or start date; unverified link; description is only a preview |
| `ready` | Band stands; Apply can enable | Verified link and nothing unknown that matters |

Silence is never a refusal: unknown work-authorization checks carry questions
to ask the employer, shown on the card. E-Verify and STEM OPT's Form I-983 are
reported separately with their evidence; I-983 is never inferred from
E-Verify.

**Experience** is judged in the posting's own words: 0–1 / 0–2 years, a
master's path with 0 years, or "recent graduates with internships considered"
are eligible; a hard 2+ minimum with no alternative is excluded from the
shortlist and held at REVIEW (never SKIP). Preferred years only affect ranking.

**The Apply button** needs a verified *destination*, not just an HTTP 200:
the employer's own record must show the employer, the requisition, that it is
accepting applications and an application path. It reads *Apply on employer
site* (an application form) or *Open employer posting* (Workday, Oracle,
custom sites). Relay links (e.g. Freehire's click-through) are stored and
labelled but never fetched. Opening the link never marks a job applied.

`config/settings.py` holds the candidate profile (`EDUCATION`, `EXPERIENCE`,
`PROJECTS`, `PROFILE_SKILLS`, `ROLE_TIERS`, `TARGET_STATES` /
`EXCLUDED_STATES`) that the matching engine consumes. These are your stated
facts: skills in `NOT_CLAIMED_SKILLS` (Spark, Databricks, dbt, Airflow,
Snowflake…) are never scored as yours until you confirm hands-on work. Change
weights or skills there, then re-score:

```bash
python scripts/rescore_all.py
python scripts/apply_candidate_profile.py --apply   # push a restated profile into the DB
```

---

## Running a scrape

**From the UI:** open **Scraper**, pick your sources, press **Start Scraping**.
Progress streams into the page; the UI stays usable while it runs. Starting a
second scrape while one is in flight returns "a scrape is already running"
rather than launching a competing one.

**From the CLI:**

```bash
python run_scrape.py
```

This reads the stored profile and never writes it — scraping cannot change your
name, email, links, graduation date or target role.

Each run records a `SearchRun` plus one `SourceRun` per source, capturing
discovered / matched / new / duplicates / rejected / duration / errors. That is
what the source-health tables read from.

---

## Scheduler — the 7-hour cycle

Runs inside the Flask process:

```
app starts
    -> startup discovery pass (unless a run finished in the last 7 hours)
    -> fetch every enabled source (concurrently) -> normalize -> dedupe -> score
       -> verify links of likely shortlist picks as each batch is stored
    -> refresh freshness + lifecycle for the whole table
    -> wait 7 hours
    -> repeat
```

```env
SCHEDULE_ENABLED=true
SCHEDULE_MODE=interval     # or 'daily'
SCHEDULE_INTERVAL_HOURS=7
SCHEDULE_HOUR=7            # used when SCHEDULE_MODE=daily
SCHEDULE_TIMEZONE=America/New_York

SCHEDULE_RUN_ON_STARTUP=true      # discover on boot when a run is due
SCHEDULE_STARTUP_GRACE_HOURS=7    # ...but not on every dev-server restart
SCHEDULE_MIN_INTERVAL_HOURS=1     # floor; 0 would be a busy loop
```

`SCHEDULE_*` set in `.env` overrides whatever is stored; leave a setting out of
`.env` to manage it from the UI instead.

> **The scheduler only runs while `python run.py` is running.** Close that
> terminal and nothing is scraped until you start it again. It does not depend
> on a browser tab being open, but it does depend on the server process. For
> scraping that survives a reboot, use Task Scheduler (Windows) or cron to run
> `python run_scrape.py` on your own interval.

Scheduled and manual runs share one scrape slot, so they cannot overlap; a tick
that lands mid-scrape stands down and the fact is recorded rather than
swallowed.

Sources fetch in parallel (`ATS_FETCH_CONCURRENCY`, `WORKDAY_TENANT_CONCURRENCY`)
while every database write stays on one thread. Greenhouse / Lever / Ashby
finish first and their results appear on Today while Workday tenants are still
being read; `SOURCE_FETCH_DEADLINE_SECONDS` (900) turns a hung source into
*failed* with whatever it already stored kept.

### Is the site current?

| Endpoint | Answers |
|----------|---------|
| `GET /api/refresh/status` | Last refresh + age, next refresh + countdown, per-source outcome, pool freshness/lifecycle counts, "new since your last visit" |
| `POST /api/refresh/now` | Run a real discovery cycle now. `202` if started, `409` if one is already running. **Not** a rescore — it hits every enabled source |
| `POST /api/refresh/seen` | Mark the feed as seen, restarting the "new since" window |
| `GET /api/schedule` | Scheduler backend, resolved cadence, next run, last run, last failure |

The same figures are on the Today page in the refresh banner. "New" is keyed on
`first_seen`, which never moves when a job is rediscovered — a job cannot
become new again by being found a second time, or by having its score change.

### The shortlist on Today

`GET /api/shortlist` classifies every candidate before it ranks anything:

| Class | Means |
|-------|-------|
| Confirmed cohort match | The stated graduation window includes May 2027 and the degree criteria fit. "June 2027 start supported" only when the stated start window says so; otherwise "Start date unknown". Stays listed after the 7-day window. |
| Likely cohort match | Explicitly a 2027 (or later-2027) cohort, with degree, window or start missing. |
| Early-career lead | Junior / associate / Engineer I or ≤2 years required, with ≥3 of your core skills. Timing unknown. |
| Timing or eligibility conflict | December 2026 grads only, a start before June 2027, an OPT exclusion, citizenship… quoted, never hidden. |

Each card shows why it matched, the cohort / graduation / start wording, the
remote or commuting restriction (Maine eligibility "unknown" unless stated),
initial OPT / STEM OPT / sponsorship-after-OPT separately with the posting's
words, the link state and the employer apply link.

A refresh checks links **while it runs**: a newly stored job the shortlist
would place is verified within seconds, and Today re-reads as matches land.
The panel shows when the list was refreshed, how long it took, when the first
verified match arrived and whether any source failed or timed out.

Changes to a stored requisition (title, cohort, start window, location,
authorization wording) are kept as history (`GET /api/jobs/<id>/changes`). A
change to a job you applied to raises an alert on Today until dismissed
(`POST /api/changes/<id>/ack`); your application status, notes and history are
never modified.

Timing a refresh on the same bytes twice (never against `instance/jobs.db`):

```bash
python scripts/refresh_benchmark.py --db COPY.db --record tape.pkl   # live, saves responses
python scripts/refresh_benchmark.py --db COPY2.db --replay tape.pkl  # same responses, same latency
python scripts/refresh_benchmark.py --today http://127.0.0.1:8080    # Today page load
```

---

## Founder Contacts

A separate page at **http://localhost:8080/founders** (linked from the sidebar)
for browsing startup founder contacts produced by the companion **JobHunt**
project's `tools/enrich_founders.py`.

* It **reads** `<JOBHUNT_DIR>/data/founder_enrichment/<version>/`, where
  `latest.json` names the current export. Set `JOBHUNT_DIR` (default
  `D:\JobHunt`) to point it elsewhere. No export means an empty page that
  says how to create one.
* Each contact shows its verification status — *verified*, *publicly found*,
  *inferred*, *needs manual review*, *invalid*, *not found* — and the evidence
  behind it. An inferred address is labelled as a guess, never as confirmed.
* Approve / reject / note decisions are saved to `manual_reviews.json` and
  never change a contact's verification status.
* **Export CSV** downloads the filtered view (formula-injection safe).
* Nothing on this page sends email.

| Endpoint | Purpose |
|----------|---------|
| `GET /api/founders` | Contacts, filterable by `status`, `email_type`, `priority`, `review`, `q`, `best_only`, `hide_invalid` |
| `GET /api/founders/summary` | Report for the current export plus review counts |
| `POST /api/founders/<id>/review` | Record `{"decision": "approved"\|"rejected"\|"pending", "note": "..."}` |
| `GET /api/founders/export.csv` | CSV of the filtered view |

---

## Testing

```bash
# Full suite
python -m pytest tests -q

# Or with plain unittest
python -m unittest discover -s tests -q

# One module
python -m pytest tests/test_freshness_policy.py -v

# JS syntax check after frontend edits
node --check frontend/static/js/app.js
```

The suite is hermetic: it makes no network calls and never touches
`instance/jobs.db`.

* `config/settings.py::_under_test` redirects `DATABASE_URL` to a throwaway
  file in your temp directory — importing `backend.app` runs migrations and
  backfills, so this has to happen before anything imports it.
* `tests/conftest.py` blocks outbound sockets, so a test that reaches the
  network fails loudly instead of silently depending on a running server.

Set `DATABASE_URL` explicitly to point the suite somewhere specific.

### Manual platform check

`tests/platform_check.py` exercises a **running** server over real HTTP,
including two live scrapes that write to that server's database. It is not part
of the suite and pytest does not collect it — run it deliberately:

```bash
python run.py                        # in one terminal
python tests/platform_check.py       # in another; exits non-zero on failure
```

---

## Maintenance scripts

```bash
python scripts/rescore_all.py             # re-score everything with the current engine
python scripts/rescore_all.py --missing   # only rows missing newer score fields (incl. posting facts)
python scripts/rescore_all.py --limit 50  # try a small batch first
python scripts/repair_dedupe_keys.py      # dry run: report stale/colliding dedupe keys
python scripts/repair_dedupe_keys.py --apply
python scripts/dedupe_existing.py         # collapse duplicates already stored
python scripts/inspect_jobs.py            # inspect what is in the database
python scripts/verify_ats_boards.py       # check every configured ATS board slug resolves
python scripts/apply_candidate_profile.py # dry run: compare config profile with stored; --apply writes
```

`repair_dedupe_keys.py` recomputes `dedupe_key` after the normalization in
`services/dedupe.py` changes. It backs the database up first, writes only keys
that do not collide, reports collisions for review, and never merges, deletes
or hides a job.

---

## Troubleshooting

**"No fresh opportunities" on Today.**
Today is scoped to postings newer than `TODAY_MAX_AGE_DAYS` (14) that classify
into a target role tier. Run a scrape, widen your location preferences in
**Profile**, or raise `TODAY_MAX_AGE_DAYS`. Older matches are still on **Jobs**.

**A source shows "Disabled".**
It is switched off (`ENABLE_<SOURCE>=false`) or missing its API key. The Scraper
page names the exact environment variable. Add it to `.env` and restart.

**Apply buttons say "Unable to verify".**
The apply link has not been checked yet, or the check was blocked. Press
**Verify** on the card. Apply is deliberately only enabled for links we fetched
and read — the button is never enabled on a guess.

**"database is locked".**
SQLite runs in WAL mode with a 30-second busy timeout, and only one scrape runs
at a time. If it persists, another process is holding the database — close other
copies of the app, or raise `SQLITE_BUSY_TIMEOUT_SECONDS`.

**A scrape is slow.**
Full-feed boards are fetched once per run and filtered locally, and sources
fetch concurrently. Workday tenants are the slowest part; results from the
other boards land on Today before they finish. Each run records
`first_result_seconds` / `first_verified_seconds` on its `SearchRun`.

**Adzuna or JSearch says "Quota not configured".**
Set the required `*_QUOTA_*` limits in `.env` (see *Metered APIs*). Until then
the provider deliberately sends no requests.

**A job is in REVIEW even though it looks like a great fit.**
Open the card: it lists what is still unknown (sponsorship, start date,
graduation window, link) and the questions to ask the employer.

**SSL errors on Windows.**
`truststore` is installed on Python 3.10+ to use the OS certificate store, and
scrapers fall back to an unverified retry for a single request. Corporate
proxies may still need `REQUESTS_CA_BUNDLE` pointed at your CA file.

**Scheduler never fires.**
Check `GET /api/schedule` → `status.running`. It only runs while `run.py` is
running.

---

## Project structure

```
find_jobs/
├── backend/          # Flask app, models, scheduler, scrape coordination
├── config/           # settings.py — candidate profile + all tunables
├── frontend/         # templates + static (CSS / JS)
├── scrapers/         # source adapters, manager, matcher, metro/LCA
├── services/         # scoring, ranking, freshness, verification, health
├── scripts/          # rescore / dedupe / inspection helpers
├── tests/            # unit + integration tests
├── run.py            # start the server (+ scheduler)
├── run_scrape.py     # one-off scrape from the CLI
└── README.md
```

---

## License

MIT — see [LICENSE](LICENSE).
