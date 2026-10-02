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
  No evidence means `unknown`.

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
| `services/enrichment.py` | Fetches full descriptions from Greenhouse / Lever / Ashby / SmartRecruiters / Workday |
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
| RemoteOK / The Muse / Remotive / Arbeitnow | API | No | on |
| Adzuna | API | `ADZUNA_APP_ID` + `ADZUNA_APP_KEY` | on if keyed |
| JSearch (RapidAPI) | API | `JSEARCH_API_KEY` | on if keyed |
| Foorilla | Public hiring pages | No | on |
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
* Anonymous depth stops at 100 listings (page 3 is "Sign in to view more"),
  which is roughly the last nine hours of intake — comfortably covered by a
  7-hour refresh.

Its list shows "3h ago", which is *Foorilla's* discovery time, not the
employer's posting date. Only the detail page's `Published:` date becomes
`date_posted`, tagged `foorilla_published`.

Toggle any of them with `ENABLE_<SOURCE>=false` (NUWorks uses the single
`NUWORKS_ENABLED` switch). A source that is off, or whose
key is missing, appears on the Scraper and Insights pages as **Disabled** with
the reason — it never reports a misleading "0 jobs".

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

`config/settings.py` holds the candidate profile (`EDUCATION`, `EXPERIENCE`,
`PROFILE_SKILLS`, `ROLE_TIERS`, `TARGET_STATES` / `EXCLUDED_STATES`) that the
matching engine consumes. Change weights or skills there, then re-score:

```bash
python scripts/rescore_all.py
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
    -> fetch every enabled source -> normalize -> dedupe -> verify -> score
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
python scripts/rescore_all.py --missing   # only rows missing newer score fields
python scripts/rescore_all.py --limit 50  # try a small batch first
python scripts/repair_dedupe_keys.py      # dry run: report stale/colliding dedupe keys
python scripts/repair_dedupe_keys.py --apply
python scripts/dedupe_existing.py         # collapse duplicates already stored
python scripts/inspect_jobs.py            # inspect what is in the database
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
The Muse and other full-feed boards are fetched once per run and filtered
locally. If a run still drags, lower the source count or raise
`SOURCE_TIME_BUDGET_SECONDS`.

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
