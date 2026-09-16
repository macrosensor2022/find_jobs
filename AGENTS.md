# AGENTS.md

Repo: **find_jobs** — JobTracker, a personal full-time job-search "command center" (new-grad Data Engineering / Analytics) that scrapes job boards, scores each posting for candidate fit, and ranks what to apply to today.

## Commands

- Run server: `python run.py` (Flask + scheduler, port from `Config.PORT`, usually 8080).
- Full test suite: `python -m pytest tests -q` (or `python -m unittest discover -s tests -q`).
- JS syntax check: `node --check frontend/static/js/app.js`
- Re-score every stored job after changing weights/skills/sponsorship:
  `python scripts/rescore_all.py` (`--missing` for only rows lacking newer fields).
- One-off scrape from the CLI: `python run_scrape.py`

## Non-negotiable invariants

These encode bugs that were fixed and must not come back.

1. **Freshness is derived from `date_posted` against *now*.** Never from
   `date_scraped`, `first_seen` or `last_seen`. The stored
   `freshness_bucket` / `freshness_hours` columns exist for SQL filtering and go
   stale between refreshes — read paths use `Job.live_freshness()` /
   `services.maintenance.live_freshness`, and `refresh_freshness` rebuilds the
   columns at startup, after every scrape, and from `rescore_all.py`.
2. **Rediscovery only moves `last_seen`.** `_merge_duplicate` must never touch
   `date_scraped` or `first_seen`. Seeing a job again is evidence it is still
   open, not that it was reposted.
3. **`date_posted` is the source's posting date or NULL.** Never substitute
   scrape time or a `date_updated` value — those go in `source_updated_at`.
   `date_posted_origin` records which it was (`feed` / `unknown`).
4. **"New" means `first_seen` within the window**, never `date_scraped`.
5. **Apply is enabled only for `application_url_status == 'verified'`.** The
   other states (`dead`, `blocked`, `redirected`, `unverified`, `unknown`) each
   say what was found and keep Apply disabled. Never construct an apply URL.
6. **A source that cannot run reports `disabled` with a reason**, never
   "success with 0 jobs". `services/source_health.py` resolves this; reasons
   name the missing config *key*, never its value.
7. **Nothing is fabricated** — jobs, companies, contacts, URLs, posting dates,
   applicant counts, sponsorship claims. Unknown is stored and shown as unknown.
8. **Scraping never writes the profile.** `run_scrape.py` used to overwrite
   name/email/links/grad date on every run, reverting UI edits. The profile is
   owned by the Profile page; `Config.EDUCATION` seeds it on first run only.
9. **Config precedence is env > stored preference > code default**, per key.
   `Config.env_overrides(NAME)` is the check; `SCHEDULE_ENV_KEYS` and
   `_PREFERENCE_ENV_KEYS` map preference keys to their env names.
10. **One switch per source.** NUWorks is `NUWORKS_ENABLED` everywhere
    (registry, `init_nuworks`, `/api/nuworks`); `ENABLE_NUWORKS` is an accepted
    alias that resolves to the same attribute.
11. **Lifecycle status is derived, never authored.** `services/lifecycle.py` is
    the single definition of `ACTIVE` / `CLOSED` / `STALE` /
    `NEEDS_VERIFICATION`. Precedence is CLOSED (dead apply URL) > STALE (age) >
    NEEDS_VERIFICATION > ACTIVE, so a posting from this morning with a dead
    link is closed, and a verified posting past `MAX_JOB_AGE_DAYS` is still
    stale. An unchecked link is **never** ACTIVE — absence of evidence is not
    evidence the job is live. Like `freshness_bucket`, the stored
    `lifecycle_status` column is for SQL filtering and goes stale as time
    passes; read paths use `Job.live_lifecycle_status()`, and
    `refresh_lifecycle` rebuilds it at startup, post-scrape and from
    `rescore_all.py`. `HIDDEN_BY_DEFAULT` (CLOSED, STALE) drops out of the
    default views but is **retained in the database** — deleting it would
    destroy the `first_seen` history that keeps "newly discovered" honest.
12. **The four scores stay separate.** `candidate_match_score` (fit),
    `opportunity_score` (attractiveness), `hidden_role_score` (§5: would I
    have missed it) and `discovery_score` (§15: how hard to find). Rules:
    `final_score` blends **only** match x opportunity x quality — hidden role
    and discovery are deliberately not in it. `services/discovery_score.py`
    takes no fit input at all (no match score, skills, education, profile,
    salary, applicant count) and a test asserts its signature stays that way,
    because if fit leaked in every consumer of both would double-count it.
    Hidden role and discovery reach the ranking only through
    `priority.bonus_for`, capped (`PRIORITY_HIDDEN_BONUS_MAX` 6,
    `PRIORITY_DISCOVERY_BONUS_MAX` 4) and gated on
    `PRIORITY_BONUS_MIN_MATCH` (55) so an obscure job with a weak fit can
    never climb the queue.
13. **`role_family.title_is_obvious` is the one authority for "would an
    ordinary seeker search this title".** Both the Hidden Role and Discovery
    scores consume it. When they each derived it locally they disagreed, and
    §5's flagship example ("Business Systems Analyst") came out obvious for
    one and obscure for the other. It is a *derived* rule (discipline words +
    an explicit allowlist), not a hand list: the previous 31-entry allowlist
    was missing 51 of the 121 taxonomy titles, which scored real postings like
    "AI Research Engineer" at 92/100 as hidden roles.
14. **Priority bands are the five in §17** — `APPLY NOW` / `HIGH PRIORITY` /
    `REVIEW` / `LOW PRIORITY` / `SKIP`. `priority.canonical_action` maps the
    pre-V2 stored values (`APPLY`->`HIGH PRIORITY`, `WATCH`->`REVIEW`) so rows
    scored by the four-band engine keep rendering; `Job.to_dict` serves the
    canonical value. Adding a band means updating `ACTIONS`, `_BAND_META`,
    the `RECOMMENDATION_UI` map in `app.js` and a `.rec-badge` CSS tone.
15. **Priority uses a confidence-aware blend.** `matching.evaluate_job`
    reports `measured_weight` — the share of the match weight that rested on
    something actually observed (`role`+`location` = 0.15 with no usable
    description; ~0.95 with one). `priority.blend_for` picks
    `PRIORITY_BLEND_CONFIDENT` at/above `PRIORITY_CONFIDENCE_MIN_WEIGHT`
    (0.50) and `PRIORITY_BLEND_LOW_CONFIDENCE` below it, shifting weight off
    candidate fit and onto posting freshness and discovery — signals known for
    every job. Both blends must sum to 1.0. Reason: the five text-dependent
    dimensions hold 0.85 of the match weight and all clamp to 50 without a
    description, pinning 90% of stored jobs to `42.5 + 0.10*role +
    0.05*location` (a 53-58 band, 132 of 279 on exactly 58). Inflating those
    scores would fabricate confidence, so the match score is left alone and
    the ranking adapts instead. Discovery has **zero** weight in the confident
    blend and is no longer a standalone bonus
    (`PRIORITY_DISCOVERY_BONUS_MAX` is 0) — it would otherwise be counted
    twice.
16. **The confidence clamp is symmetric: a provisional posting renders as
    `REVIEW`, nothing else.** Both extremes are claims that need evidence.
    `LOW PRIORITY`/`SKIP` assert a poor target; `APPLY NOW`/`HIGH PRIORITY`
    recommend applying. A posting with no usable description has had neither
    its requirements, skills nor seniority checked, yet can reach `APPLY NOW`
    numerically on freshness and opportunity alone — two live jobs were
    sitting in `HIGH PRIORITY` that way. `recommendation_for(score,
    confident=False)` therefore returns `REVIEW` for every score, with a
    direction-specific reason, while the **numeric priority score is
    untouched and still orders the list**. Same rule as unknown sponsorship
    staying `unknown` and an unchecked apply URL staying
    `NEEDS_VERIFICATION`. Consequence: on the current pool `LOW PRIORITY` and
    `SKIP` are **empty** and 92% of jobs are `REVIEW` — correct, and the
    briefing reports `scoring_confidence.provisional` so the UI says why.
    `confident=None` (default) applies no clamp, keeping older callers intact.
    `priority.clamped_band` reports whether the clamp changed the band.
17. **Signal and title matching is token/phrase aware, never substring.**
    `role_family._signal_hits`, `_title_family`, `_is_qa_only` and
    `discovery_score.title_obviousness_score` all go through
    `text_utils.word_present`. Plain `s in text` matched short signals inside
    unrelated words and gave career families to cleaners and accountants:
    `git` matched "SimplifyJobs Git**Hub**" in every github_newgrad stub
    description (classifying 16 visible postings as Software Engineering),
    `ssis` matched "a**ssis**tant", `aws` matched "l**aws**", `rag` matched
    "ave**rag**e". 191 stored rows carried the wrong family. `word_present`
    anchors on non-alphanumeric boundaries and still handles multi-word
    phrases, separator variants ("power-bi") and trailing plurals ("data
    pipelines"). `tests/test_scoring_engine` had pinned this bug class for the
    skills extractor since before V2 — the family classifier simply bypassed
    it. Adding a short signal or title to the taxonomy is safe now, but check
    it against `test_phase4_corrections`.
18. **Freshness has two vocabularies and they are not interchangeable.**
    `Config.FRESHNESS_BUCKETS` (hot/fresh/recent/aging/old/stale, 6h-14d) feeds
    the opportunity score — changing it changes scoring. The §11 display
    categories (`NEW` <=7d / `RECENT` 8-14d / `AGING` 15-30d / `STALE` >30d /
    `UNKNOWN`) live in `services/freshness.CATEGORY_*` and exist only for the
    dashboard. Both derive from `date_posted` and nothing else; a posting with
    no date is `UNKNOWN` in both, never a band.
19. **The dashboard leads with NEW + RECENT and says what it left out.**
    `services/dashboard.build_dashboard` defaults to
    `freshness.DEFAULT_CATEGORIES` and reports `scope.excluded_by_scope` plus
    `lifecycle` counts, so hiding the rest of the pool is always visible
    rather than silent. Sections reuse `briefing.realistic_filters`, so
    Today / the dashboard / the Jobs list cannot disagree about what is
    applyable, and CLOSED / STALE are excluded in exactly one place.
20. **`/api/jobs` history must stay reachable in one parameter.** Three
    independent gates (`lifecycle_status`, `is_expired`, `is_hidden`) each
    filtered CLOSED/STALE, so asking for them returned nothing. `wants_inactive`
    is computed once from the request and relaxes the expiry gate when the
    caller explicitly asks for a hidden-by-default lifecycle status or the
    STALE freshness category. `is_hidden` stays separate — that is "the user
    dismissed it", a different concept.
21. **A provisional job is never dressed up as an assessed one.**
    `Job.to_dict()['match_is_provisional']` is deliberately **tri-state**:
    `True` provisional, `False` assessed, `None` never re-scored. Returning
    `False` for an unscored row made it render as assessed. The card shows
    three distinct chips (`prov-yes` / `prov-no` / `prov-unknown`) and a
    dashed left border for provisional, so §4 holds visually and not just in
    the payload.
22. **Every score shown on a card carries its explanation.** A `hidden_role_score`
    with no reason (127 of 142 rows had one) is exactly the unsupported claim
    the product forbids — `hidden_role.evaluate_hidden_role` now sets a summary
    whenever the score is above zero, including the cross-family case.
23. **Industry evidence has to be specific, and UNKNOWN beats a guess.**
    Two protections in `services/industry`, both from measured false
    positives:
    (a) `signal_present` uses `word_present`, so a signal cannot match inside
    another word — `ore` in "m*ore*"/"c*ore*"/"bef*ore*" had put 79 postings
    (Deloitte, TikTok, Yum! Brands) in *Mining / Materials*, and 242 of 809
    rows carried the wrong industry;
    (b) `industries.NEGATIVE_CONTEXTS` blanks phrases where a real word does
    not mean its sector — "data mining" is not mining, "bank partnerships" in
    a benefits list is not banking. `NEGATIVE_COMPANY_CONTEXTS` does the same
    for company names ("Goodwill Industries" is a charity).
    Generic words are simply **not configured as signals**: `internet`,
    `saas`, `campus`, `payments`, `plant`, `grid`, `network`, `agency` were
    each removed or narrowed to a phrase after mislabelling real employers
    (an "internet costs" reimbursement made Allstate a Technology company;
    "Campus Data Engineer Intern" made Jump Trading an Education employer).
    Short *domain acronyms* — `plc`, `hl7`, `lims`, `itar`, `reit`, `iiot`,
    `ltl` — are deliberately kept: they are unambiguous jargon and safe behind
    word boundaries. Length is not the risk; **genericness** is.
    When the evidence does not hold up, the answer is `UNKNOWN` with empty
    `evidence` — never a plausible-looking industry.
24. **Enrichment fetches text; it never writes a date it had to guess.**
    `services/enrichment.py` reads the employer's own ATS record for postings
    whose description is too thin to score. Only a **create-time** field may
    become `date_posted` -- Greenhouse `first_published`, Lever `createdAt`,
    Ashby `publishedAt`, SmartRecruiters `releasedDate`, Workday `startDate`.
    `updated_at` never can: an employer editing a posting today does not make
    it new today. Workday's list endpoint reports only a relative age
    ("Posted 30+ Days Ago") and is deliberately unused, because that cannot
    become a date without inventing precision. Future-dated values are
    rejected. The first live run corrected 49 dates and **48 moved older** --
    one posting the GitHub feed dated 2026-08-18 was first published in 2020.
25. **Three different failures, three different meanings.** A 404 from a
    *live* board means the posting is gone (`GONE`, apply URL marked dead,
    lifecycle CLOSED). A 404 from a dead board tells us nothing (`FAILED`).
    A 401/403/429 means the host refused *us* (`BLOCKED`) -- several Workday
    tenants sit behind a WAF -- which is an access limit on our side and is
    never evidence about the posting. Collapsing these would either hide dead
    links or delete live jobs.
26. **Discovery must never starve a family.** `services/discovery.py` selects
    terms **per family**, not "next N from a flat list" -- the flat approach
    covered four of seven families per run. `careers.all_query_variants()` is
    ordered family-major for the same reason, so a truncating caller still
    covers every lane. This is the bug that left Database and Cloud with one
    job each in a pool of 882; both properties have regression tests.
27. **Work authorization is answered in three states, never two.**
    `services/location_pref.py` returns `us_eligible` as True / False /
    **None**, and `None` -- the posting never said -- must not be read as
    either answer. An explicit US marker (`, XX`, a spelled state,
    `United States`, `USA`, `US`) beats any city name, which is what keeps
    `Vancouver, WA` and `Dublin, OH` in the United States. Remote does not
    launder a country: `Remote - Spain` is Spain, and printing "Remote (US)"
    on it was a fabricated claim about the one attribute an OPT candidate
    cannot work around. `us_eligible=False` clamps the positive bands to
    REVIEW -- a clamp, not a push down to SKIP, because SKIP is a claim about
    *fit* that a location cannot support. Nothing is hidden or deleted: the
    numeric priority score is untouched and every posting stays reachable
    through the filters.
28. **A contradictory preference is resolved toward wanting the job, and
    every default view names its own filters.** `PUT /api/preferences`
    writes whatever JSON it is handed, and the stored row had come to list 27
    states in both `preferred_states` and `excluded_states` -- every state
    the user had actually chosen. The exclusion check runs first, so MA, NY,
    TX, OH, GA and CA all scored 15.0, under `LOCATION_BLOCK_MAX`, and 484
    postings were hard-blocked out of every default view. Choosing a state is
    an explicit act; a stale exclusion is not, so `get_preferences` drops the
    contradiction and logs it. The wider rule: a gate that decides what the
    user sees must be **named** in `realistic_filters`. Full-time-only held
    for months only because internships happened to fail the role-tier and
    quality conditions -- 8 reached a positive band anyway -- so `job_type`
    is now a condition of its own, with NULL passing because an unrecorded
    type is not evidence of an internship.
29. **A hidden role means "you would not have found this", not "the title
    and the description disagree".** `role_family.title_is_obvious` decides
    first, **before** the classifier's `method`; asking `method` first let
    "Generative AI Associate" score 97 under the reason "Title names no
    career family", two authorities disagreeing about one title. Because all
    seven families are targets, a title in any of them is one the user
    searches, so an obvious title scores 0 however the description leans.
    Ignoring this cost 204 of 271 scored postings (75%) to obvious titles
    and filled Hidden Gems with "Associate Data Engineer" and "Data
    Scientist" -- breaking the one section whose whole job is surfacing what
    you would otherwise miss.
30. **Every ATS board slug must resolve.** A 404 board returns zero jobs from
    inside a source reporting `success`, which is how five dead slugs went
    unnoticed. `AtsBoardScraper.health_summary()` / `failure_message()` report
    per-board outcomes into `SourceRun.message` even on an otherwise
    successful run, and `scripts/verify_ats_boards.py` checks the configured
    list. Never invent a replacement slug — verify it against the live API or
    remove the board.
31. **A refresh must actually fetch sources.** Rescoring rows, recomputing
    dashboard statistics, reordering a list or bumping timestamps is not a
    refresh. `/api/refresh/now` and the scheduler both go through
    `backend/scheduler.run_daily_search` -> `JobScraperManager.scrape_all`,
    which invokes every enabled adapter over the network. There is exactly one
    definition of "run a discovery cycle"; do not add a second entry point
    that skips the adapters and still reports a refresh.
32. **A source's own discovery time is not a posting date.** Foorilla's feed
    labels each row "Found 3h ago" — that is when *Foorilla* saw it, a third
    party's `first_seen`. Only its detail page's `Published: YYYY-MM-DD`
    becomes `date_posted`, tagged `date_posted_origin='foorilla_published'`
    so it is distinguishable from an employer-supplied `feed` timestamp. A
    listing whose detail page was not fetched (the budget is bounded) keeps
    `date_posted` NULL. The "found" age is kept as `source_seen_age` for
    diagnostics and never reaches freshness. See the four-clock rule in #1:
    source posting date, our `first_seen`, our `last_seen`, and the refresh
    time are four different facts.
33. **An undisclosed employer is not an identity.** Foorilla's public pages
    redact the company to one initial, so every row from it carries the same
    `UNDISCLOSED_COMPANY` sentinel. `services/dedupe.is_undisclosed_company`
    gates three places that would otherwise fold unrelated postings together:
    `build_dedupe_key` (falls back to the URL), the company+title branch of
    `_job_exists`, and its source+title+location catch-all. `employer_radar`
    excludes it too — grouping on it produced a "company" with ten openings on
    the Today page. Never reconstruct the employer from the URL slug.
34. **The production refresh interval is 7 hours and is proved by simulation,
    never by shortening it.** `scheduler._compute_next_run` and
    `_should_run_on_startup` are pure functions of (now, interval, last run),
    so `tests/test_refresh_cycle.py` exercises a seven-hour cycle by moving
    `now`. `Config.SCHEDULE_INTERVAL_HOURS` is asserted to be `7.0` by a test.
    A stored preference can change the cadence but is clamped by
    `SCHEDULE_MIN_INTERVAL_HOURS` — `0` would be a busy loop.
35. **Claim the scrape slot inside the request, not in the worker thread.**
    `/api/refresh/now` calls `scrape_state.begin()` synchronously so a second
    click gets a truthful 409. Checking `is_running()` and *then* spawning left
    a window where two callers both saw "idle" and both got 202, while only one
    actually scraped. `run_daily_search(..., claimed=True)` is how the caller
    says the slot is already theirs. A tick that stands down is recorded via
    `scrape_state.record_skip` — "did not run" and "deliberately stood down"
    are different facts.
36. **`/api/*` responses are never cacheable.** `_no_store_api_responses` sets
    `no-store` on every one. Flask sets no cache headers of its own, which
    leaves it to heuristic caching — and a browser answering a conditional GET
    from its own cache is exactly the "I refreshed and the site still shows
    yesterday's jobs" symptom, with the server none the wiser.
37. **`pool.total` and `/api/stats.total_jobs` answer different questions.**
    `total` is every row ever stored (nothing is deleted, so it only rises);
    `visible` excludes rows the user hid and is what `/api/stats` reports. Both
    are returned by `refresh.pool_snapshot` under those names precisely so the
    two endpoints cannot be read as disagreeing.

## Architecture (services/)

- `services/ranking.score_job(...)` is the single scoring entry point; it returns a `result` dict consumed by `apply_to_model(job_model, result)`.
- `services/rescore.py` is the single **re**scoring path — the CLI script, the app's startup task, and any backfill all go through `rescore_jobs`. Adding a scored field means adding it to `needs_rescore` too, or existing rows silently keep NULL.
- `services/briefing.py` — `today_rank_score` (Today's ordering: freshness × relevance × actionability, deliberately *not* `ORDER BY final_score`), `realistic_filters` (age measured on `date_posted` against a cutoff computed now), `source_metrics` (per-source health covering every registered source, not just ones that ran).
- `services/maintenance.py` — `refresh_freshness`, `backfill_seen_timestamps`, `live_freshness`.
- `services/lifecycle.py` — canonical `ACTIVE`/`CLOSED`/`STALE`/`NEEDS_VERIFICATION`; `refresh_lifecycle` rebuilds the stored column.
- `services/source_health.py` — enablement + health labels. `STATUS_EMPTY` ("ran, found nothing") is deliberately distinct from `STATUS_DISABLED` and `STATUS_FAILED`.
- `services/application_sync.py` — `Application` is canonical; `Job.application_status` / `is_applied` / `applied_date` are derived. Every status write goes through `sync_job_from_application` or `sync_application_from_job`.
- `services/verification.py` — `verify_url` returns verified / dead / blocked / redirected / unverified / unknown. Only `verified` is in `APPLYABLE_STATUSES`.
- `services/priority.py` — `recommendation_for` returns **uppercase** actions, five of them (`APPLY NOW`/`HIGH PRIORITY`/`REVIEW`/`LOW PRIORITY`/`SKIP`); `canonical_action` resolves pre-V2 values; `bonus_for` applies the capped, fit-gated hidden/discovery nudges; `application_priority(..., explain=True)` returns the component split; `application_readiness` caps at 94; `application_effort` returns band strings (`5-10 min` … `40+ min`) or `None`.
- `services/matching.py` — also reports `measured`, `measured_weight` and `has_description`; an unknown `authorization` is dropped from the weighted average rather than averaged in as a dead neutral 50.
- `services/hidden_role.py` — §5/§15 Hidden Role Score from title mismatch, responsibility overlap, transferable skills and career pathway. An obvious title scores **0** by definition. `transferable_skills` returns `None` (weight redistributed) rather than 0 when the description is too thin to judge.
- `services/discovery_score.py` — §15 Discovery Score from source directness, title obviousness, source breadth, industry obscurity and market obscurity. No fit input by construction; unknowns score neutral (50), never favourable.
- `services/dashboard.py` — Phase 5 read model: `build_dashboard` (five priority sections + scope), `family_counts`, `freshness_counts`, `lifecycle_counts`. Read-only; never writes or rescores.
- `services/discovery.py` — the family x industry x location matrix and the rotating `query_plan`. Cursor persisted in a `Preference` row; every run covers every family.
- `services/enrichment.py` — description enrichment from Greenhouse, Lever, Ashby, SmartRecruiters and Workday. Outcomes: `enriched`, `unchanged`, `gone`, `blocked`, `failed`, `empty`, `unsupported`.
- `services/role_family.py` — `classify_family` → 7 families incl. `DATA_AUTOMATION` + `hidden_fit`; `is_data_automation` excludes QA-only (Selenium) roles.
- `services/skill_gaps.py` — `skill_gap_matrix(job)` returns `MATCHED`/`PARTIAL`/`MISSING`. Requires description ≥ `Config.MIN_DESCRIPTION_CHARS` (200) or returns a thin-description note.
- `services/analytics.py` — `build_analytics`, `employer_radar`, `search_health`. Use `from sqlalchemy import case` (not `func.case`).

## Scrapers

- `Config.FULL_FEED_SOURCES` lists boards that ignore the keyword argument and return one full feed (`remoteok`, `arbeitnow`, `themuse`). The manager fetches these **once** per run and filters locally via `_filter_by_keywords`. Looping keywords re-downloaded the same payload 12× — The Muse alone took >10 minutes. **Remotive is not in this list**: it passes the keyword to the API as a server-side `search` param, so one keyword-less call returns a narrower set.
- `scrape_source` returns `status` / `rejected_breakdown` / `duration_seconds`; `_record_source_run` persists them. One source failing never stops the run.
- `_filter_and_score` sets `self._last_rejections` — a per-reason counter the Scraper page reads.
- `scrapers/foorilla_scraper.py` reads foorilla.com's **public hiring pages**, not its API. The documented REST API (`/api/v1/`, see `/api/llms.txt`) returns `401 Unauthorized` without an `Api-Key`, and a key needs a paid PRO+ subscription; the CSV/JSON export at `/hiring/jobs/latest/export/` 302s to `/account/` with "Subscribe to PRO to access this feature". `robots.txt` allows `/hiring/jobs/`; it disallows `/hiring/companies/` and `/hiring/jobs/*/apply/`, and this module touches neither — `application_url` points at the public detail page, which carries the Apply button. Anonymous depth is capped at 2 pages (100 listings, ~9h of intake) by the site itself, not by us.
- Foorilla behaves like a full-feed source: `search_jobs` ignores its `keyword` argument, `scrape()` does one bounded pass and then budgeted detail fetches (`FOORILLA_DETAIL_BUDGET`). Its US gate (`is_us_location`) is deliberately conservative — a bare "Remote" is not evidence of a US worksite, and an ambiguous "Lexington County" is left out rather than assumed. Its counters surface through `health_summary()` / `failure_message()` like the ATS scraper's.

## Backend / API

- `backend/scrape_state.py` holds one process-wide scrape slot. Both `/api/scrape/start` and the scheduler call `begin()`; the loser gets `ScrapeInProgress` (409 / skip). Do not add a third path that scrapes without claiming it.
- `backend/scheduler.py::start` is idempotent; `status()` reports running / next run / last run / last failure / the resolved cadence. The fallback timer thread publishes `_fallback_next_run` because, unlike APScheduler, it has no job store to ask — without it the Scheduler panel showed "next run: —" whenever APScheduler was absent.
- `services/refresh.py` adds **no** store of truth: it reads `SearchRun` / `SourceRun` / `Job` back and only persists the user's last visit (in `preference`). A `SearchRun` still saying `running` with no live scrape is reported as `interrupted`, not as "still going" — a killed process leaves that row behind forever.
- `_migrate_schedule_sources` adds newly registered `DAILY_SOURCES` to an existing stored `schedule` preference, once per source (tracked under `schedule_migrated_sources`). Without it, adding a source to config had no effect on the *scheduled* run — the preference row kept winning and the source only ever ran from the UI button. It never re-adds a source the user removed.
- API errors return JSON via the `HTTPException` + `Exception` handlers — never HTML, never a traceback.
- `Job.to_dict(summary=True)` truncates descriptions for list endpoints; the detail route sends the full text.
- `backend/models.py::_iso` attaches UTC to naive datetimes before serializing. Without it `new Date()` reads them as local time and every timestamp renders as "Just now".
- New DB columns go in the column-map in `_migrate_add_columns`; existing rows are not backfilled automatically.

## Frontend (Phase 5)

- Today renders, in order: briefing strip, V3 grid, `#dashScopeBar` (freshness
  scope + what is excluded), `#familyNav` (all seven families, zero included),
  `#dashSections` (Apply now / High priority / Review / Hidden gems / Just
  posted). The old flat ranking survives inside a collapsed
  `<details class="legacy-top-jobs">` — it was working, so it was kept.
- Card chips come from single-purpose helpers: `freshnessCategoryChip`,
  `provisionalChip`, `lifecycleChip`, `familyChip`, `industryChip`,
  `hiddenRoleChip`, `discoveryChipScore`, `whyRecommended`. Every one degrades
  to an empty string rather than inventing a value, and
  `canonicalRecommendation` resolves pre-V2 band names before display.
- Family / industry dropdowns are populated from `/api/config/careers` at
  runtime, never hard-coded, so they cannot drift from the taxonomy.
- `freshnessCategoryChip` shows the coarse band **and** the exact age, so the
  label is falsifiable. `FRESHNESS_UI` (fine buckets) and
  `FRESHNESS_CATEGORY_UI` (§11 bands) are both present on purpose.

## Frontend

- `#refreshBanner` at the top of Today is the answer to "is this current?": last refresh age, next refresh countdown, the per-source outcome of the last run, and the pool as it stands. It reads `/api/refresh/status` only — nothing is derived from "the page just loaded", so it reads the same after a restart as before one.
- Two buttons, two jobs, deliberately distinct: the header's **Reload view** re-reads the current view from the API; **Refresh jobs now** in the banner runs real discovery. Conflating them is how "I refreshed and nothing changed" starts.
- `pollRefreshUntilDone` polls every 3s while a run is in flight and calls `reloadAfterRefresh()` when it ends, so the database changing underneath an open page does not leave the page showing the pre-refresh state. It also starts on its own when the banner finds a run already in progress (the scheduler's, or another tab's).
- The Jobs page defaults to `sort_by=fresh_first` — freshness *bands* first, relevance within each band. It is a sort, not a rescore: no stored score changes and `total` is unaffected, only the order.
- `frontend/static/js/app.js` — `freshnessChip` (live posting age) and `discoveryChip` (first-seen, labelled as discovery) are separate on purpose. `parseApiDate` repairs a missing timezone defensively.
- `renderSourceHealth` must keep showing *why* a source produced nothing.
- CSS in `frontend/static/css/command-center.css`. Wide tables need both `max-width: 100%` and `min-width: 0` on their wrapper or they push the page sideways on mobile.
- NUWorks JS is dormant (no markup, never initialized) but the backend routes are live — see the comment above `initNUWorks`.

## Testing conventions

- The suite is hermetic. `tests/conftest.py` blocks outbound sockets and pins
  `DATABASE_URL` to a temp file. `tests/platform_check.py` is the *manual*
  live-server check — it is deliberately not named `test_*` and its functions
  are `check_*`, because pytest collected it before and every check reported
  green even against a dead port, while two of them scraped into the real DB.
- API tests use `app.test_client()` against the isolated DB
  (`tests/test_api_contract.py`), never real HTTP.

- Tests import services with `sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))` so they run under plain `python -m unittest`.
- `config/settings.py::_under_test` points `DATABASE_URL` at a temp file when a test runner is detected, and `Config.TESTING_MODE` suppresses the startup background tasks. Importing `backend.app` runs migrations and backfills, so **without this the suite rewrites `instance/jobs.db`**. Setting `DATABASE_URL` explicitly always wins.
- Keep effort/readiness/recommendation assertions aligned to the *actual* returns (uppercase actions, band strings, ≤94 readiness cap).

## Gotchas

- `application_effort` banding: do NOT invert the bands (`40+` → `'40+ min'`).
- Always `node --check app.js` after editing the frontend.
- Never invent applicant counts — `competition_signal` is set only from legitimate source data via the updater.
- SQLite runs in WAL with a 30s busy timeout (pragmas applied per-connection in `backend/app.py`). Keep transactions short in the scrape path.
