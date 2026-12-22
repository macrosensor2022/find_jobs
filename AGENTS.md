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
    `NEEDS_VERIFICATION`. (Since #39, `SKIP` is no longer empty: it is also
    where a hard eligibility failure lands.) Consequence: 92% of jobs are `REVIEW` — correct, and the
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
38. **A relaying source discovers; the employer's record decides.** Freehire
    (`scrapers/freehire_scraper.py`) relays postings from employer ATSs. Its
    `created_at` (what `open_within_days` filters on) is Freehire's own
    first sighting -> `source_first_seen_at`, never `date_posted`. Its
    `posted_at` becomes `date_posted` (`freehire_posted`) only when it is not
    later than `created_at`, not in the future and not `fake_freshness` — a
    live Greenhouse row was "posted" two days after Freehire first saw it.
    It must also be at least `CRAWL_TIME_TOLERANCE_SECONDS` (60) *before*
    `created_at`: rows relayed from Paycom and Zoho Recruit carried
    `posted_at == created_at` to the second — Freehire's crawl time standing
    in for a board that gave no date.
    `RELAYED_DATE_ORIGINS` lets such a date fill a NULL in
    `_merge_duplicate` but never move a known date newer. Freehire's LLM
    `enrichment` labels (seniority, visa, experience, salary) are not
    evidence; only an explicit non-full-time `employment_type` is used, and
    only to exclude. Enrichment treats its truncated preview as needing the
    employer text (`description_source='freehire_preview'`, which travels
    with the body through `_merge_duplicate`), and may read a posting by
    the relayed `source_upstream_id` when the apply URL is an unparseable
    career site — but **only a fetch through the apply URL itself marks it
    verified**, so Apply still waits on the employer link (#5). Until the
    employer posting has been read, `ranking.score_job` holds the *band* of
    a relayed preview at `REVIEW` (#16): ~1,000 characters clears
    `MIN_DESCRIPTION_CHARS` without having read the whole requirements list.
    The numeric score, blend and thresholds are untouched. The scheduled run
    rescores `enrich_jobs(...)['changed_ids']` straight away so the clamp
    lifts in the same cycle; a preview whose upstream board cannot be read
    (iCIMS, Oracle, ...) stays `REVIEW`, which is the point.

39. **Eligibility gates the band and Apply; the scores never move.**
    `services/eligibility.evaluate` runs inside `score_job` and returns
    `failed` / `needs_review` / `ready`, stored as
    `priority_breakdown['eligibility']` and read by `Job.eligibility()`.
    `priority.gate_recommendation` turns `failed` into `SKIP` (reason quotes
    the failure and its evidence) and holds `needs_review` at `REVIEW`.
    `can_apply` needs a verified link **and** `ready`; a row with no verdict
    is not `ready`. Hard failures: a citizenship / clearance / citizen-PR /
    export-control requirement, a sponsorship refusal scoped to the future
    ("now or in the future", "current or future", "future sponsorship"), the
    existing experience/role hard drop, a dated start before
    `Config.EARLIEST_START_DATE` (June 2027; graduation windows still compare
    with `Config.EDUCATION`'s graduation), an explicitly non-full-time
    title/field, a dead link. Everything unknown or ambiguous — sponsorship
    not stated, a bare refusal that says nothing about OPT ("we do not
    sponsor", "Sponsorship Available: No", "no sponsorship required" — see
    #40), "without restrictions" / "unrestricted authorization", no
    graduation window or start
    date (a "new grad" label alone is not one), required years the profile
    cannot be checked against (**preferred** years are not a barrier),
    full-time not stated, an unverified or job-board link, a preview — is
    `needs_review`, never `ready`. E-Verify and cap-exempt status are not
    sponsorship evidence (E-Verify is kept as an `auth['notes']` entry).
    Work authorization is three checks: `authorization` (sponsorship; "open
    to OPT" is not a sponsorship promise), `opt` and `stem_opt` (E-Verify
    **and** Form I-983, each with its state, evidence and `source` —
    `posting` or `external_lookup`). Only an exact name match may confirm
    E-Verify from the lookup; `Job.is_everify` does not record the match
    kind, so it is always "possible name match — verify". I-983 is never
    inferred from E-Verify; an explicit "we support STEM OPT" is `ok` and
    lists what it `confirms`. Explicit refusal (STEM OPT, I-983, E-Verify
    participation, or OPT/STEM OPT named inside a refusal sentence) fails and
    quotes `matched_text`. Silence is `unknown` — never a refusal — and
    carries `questions` for the employer, shown on the card; it still holds
    the job at REVIEW. A
    non-US worksite stays a REVIEW clamp, not a failure (#27). The scheduler
    and `POST /api/jobs/<id>/verify` rescore after a link check because the
    verdict reads the link state.

40. **A sponsorship refusal is only a verdict when it rules OPT out.** User
    rule, 2026-10-27. Post-completion OPT needs no employer sponsorship, so
    "we do not sponsor" alone does not say whether an F-1 graduate can
    start. `sponsorship._classify_text` therefore checks every
    `AUTH_BLOCKING_PATTERNS` match for a hard block first —
    `Config.AUTH_HARD_BLOCK_REASONS` (citizenship, clearance, citizen/PR
    only, ITAR) or `AUTH_FUTURE_SCOPE_PATTERN` in the evidence sentence,
    which the candidate's `needs_future_sponsorship` answers "yes" — and
    reports those RED; any other refusal is YELLOW with "how OPT is treated
    is not stated" and the OPT + sponsorship questions. An explicit OPT /
    STEM OPT refusal still fails through the `opt` / `stem_opt` checks
    (#39). Moving bare refusals to YELLOW also takes them out of the
    `sponsorship_status != 'red'` gate in `briefing.realistic_filters`, so
    they are visible at REVIEW rather than silently hidden.

41. **The candidate profile is the user's statement, not scraped text.**
    `Config.EDUCATION` / `EXPERIENCE` / `PROJECTS` / `PROFILE_SKILLS` hold
    what the user stated (2026-10-27). `PROFILE_SKILLS` is what scores every
    job (scrape and rescore pass no DB skills), so proficiency 5 is reserved
    for the named production tools and `NOT_CLAIMED_SKILLS` (Spark, Fabric,
    Azure AI Foundry, Databricks, dbt, Airflow, Kafka, Flink, Snowflake,
    ERP, PHI) never enter it without the user confirming hands-on work.
    `PROFILE_SKILL_EVIDENCE` and `ProfileSkill.evidence` say where each skill
    is evidenced (`professional` / `project` / `stated`), and
    `ProfileProject.status` separates `completed` from `in_progress`;
    resume tailoring must not present a project or stated skill as
    professional experience. Startup seeding fills empty tables only (#8);
    `scripts/apply_candidate_profile.py --apply` is the explicit way to push
    a restated profile into the database.

42. **Greenhouse's posting date is `first_published`.** The list API returns
    `first_published`, `updated_at`, `requisition_id` and
    `application_deadline`; `GreenhouseScraper` used to store `updated_at` as
    `date_posted`, so an employer re-saving its board (Twilio, Stripe) made
    roles first seen in August read as "posted today". `updated_at` goes to
    `source_updated_at` only. Rows stored before the fix keep their date --
    a rediscovery never moves a known date older (#2) -- until enrichment
    or an explicit rescore reads the employer record.

43. **Workday and Oracle career sites are read from their own records.**
    `WorkdayScraper` (inside the `ats` source, `Config.WORKDAY_BOARDS`, each
    tenant/site verified live) searches only `WORKDAY_SEARCH_TERMS` and
    turns a search hit into a job **only from its detail record**:
    `startDate` (create-time, #24), `jobReqId`, `endDate` and the employer's
    own `externalUrl` -- never a URL assembled from parts (#5). Detail reads
    are budgeted, spent tier-1 titles first, and skipped for hits the search
    result already rules out (named non-US worksite, a `SENIORITY_REJECT`
    title); a posting already stored is re-emitted under its stored URL,
    which only moves `last_seen`. Enrichment reads Oracle Recruiting Cloud
    (`_fetch_oracle`): `ExternalPostedStartDate` is the only date it takes,
    and its requisition fields ("Employee Class: Limited Appt", "FTE%: 15")
    are appended to the text so a partial appointment cannot read as
    full-time. An empty Oracle answer is GONE only when the site still
    lists other requisitions (#25).

44. **`requisition_id` and `closing_date` are the employer's, or NULL.**
    Filled from Greenhouse, Workday and Oracle fields only. A merge fills
    the requisition if empty and lets the closing date follow the employer
    (an extended deadline replaces the old one). A closing date that has
    fully passed (open through that day) makes the lifecycle `CLOSED`,
    after a dead link and before age.

45. **Work authorization and start fit have one definition each.**
    `eligibility.work_authorization_state` (`blocked` > `verify` >
    `supported` > `unknown`, from the `authorization` / `opt` / `stem_opt`
    checks) and `start_fit_state` (the `timing` check) feed the card, and
    `/api/jobs?work_auth=` / `start_fit=` evaluate the same precedence in
    SQL over the stored verdict -- a test asserts they agree. Future-scoped
    refusals that name no "sponsorship" or "visa" ("not eligible for
    immigration/work authorization support now or in the future", "without
    need now or in the future for sponsorship", "unable to consider
    applicants who require ... at any point", "do not apply if ... you will
    need immigration support") are hard blocks; "may affect our ability to
    employ you" stays `verify`. Hub metros (`DEPRIORITIZED_METROS`) score
    `DEPRIORITIZED_METRO_SCORE` (30, above `LOCATION_BLOCK_MAX`) unless the
    role is remote or the string names a preferred state: deprioritised,
    never hidden.

46. **Discovery fetches concurrently and stores serially.** Measured
    2026-11-25: a serial run spent 1,178s fetching, 1,070s of it in the 50
    Workday tenants, and nothing from the employer boards was stored until
    the last of 111 boards returned. `scrape_all` now runs each API source's
    network phase (`fetch_source_batches`) in its own thread; every DB write
    (filter / score / dedupe / store, `_store_batch`) stays on the calling
    thread, one batch at a time. `AtsBoardScraper.iter_board_batches` reads
    boards with bounded pools (`ATS_FETCH_CONCURRENCY`,
    `WORKDAY_TENANT_CONCURRENCY`) and yields each board as it finishes; one
    Workday tenant is still read by one worker, serially, with its pause, so
    per-host pacing is unchanged, and the detail budget is a lock-protected
    `DetailBudget`. Sources ranked after the employer ATSs
    (`SOURCE_PRIORITY`) are held until `EMPLOYER_SOURCES` finish, so a relay
    still merges into the employer's row (#38). `SOURCE_FETCH_DEADLINE_SECONDS`
    turns a hung source into `failed` with what it stored kept. Worker threads
    have no app context: anything a fetch needs from the DB (location prefs,
    the Workday known-URL map) is read before the threads start. Timings are
    persisted: `SourceRun.fetch_seconds` / `process_seconds` /
    `first_batch_seconds`, `SearchRun.first_result_seconds`.

47. **The shortlist is a read model with the user's weights.**
    `services/shortlist.build_shortlist` (`GET /api/shortlist`, the Today
    panel) screens with the stored eligibility verdict, orders with
    `SHORTLIST_WEIGHTS` (duties 40 / timing 25 / authorization 20 /
    freshness 10 / preference 5) and writes nothing; the priority blend and
    bands (#15/#16) are untouched. Every exclusion is counted under its reason
    (`EXCLUSION_LABELS`). Initial OPT, STEM OPT and sponsorship-after-OPT are
    three fields with quoted evidence; a bare refusal (sponsorship.py's
    "how OPT is treated is not stated") is a **restricted lead**, never a
    primary pick and never an OPT refusal (#40); silence is
    "Unknown — ask recruiter". Windows are 24h -> 72h -> 7d on `date_posted`;
    an undated posting only enters the 7-day step, on `first_seen`, labelled
    as such. "Apply now" needs a verified, non-relay employer link
    (`RELAY_APPLY_URL_MARKERS`) and an assessed description. The "why"
    sentence credits each skill to the `Config.EXPERIENCE` entry that used it
    (#41). Post-scrape verification checks shortlist candidates first.

48. **A transient link failure is not evidence.** `verify_url` retries
    timeouts, connection errors and 5xx (`VERIFY_TRANSIENT_RETRIES`);
    `apply_verification` never downgrades a `verified` link on an
    unreachable result and only stamps `last_verified_at` when the page
    actually answered, so lifecycle ages it to NEEDS_VERIFICATION honestly
    instead of it reading as freshly verified. A same-host bounce to a board
    root, a listing/search path or Greenhouse's `?error=true` is
    `redirected`, not verified.

49. **Identifiers before fuzzy identity.** `_job_exists` matches the
    employer's `requisition_id` (same employer, compatible location) before
    URLs, and `dedupe.identifiers_conflict` stops the dedupe-key and
    company+title branches from merging two postings whose requisition ids,
    or cohort years ("New Grad 2026" vs "2027"), differ — `normalize_title`
    drops the year, so without the guard two cohorts collapsed into one row.
    `same_requisition` deliberately does **not** compare titles or cohort
    years: employer + requisition is the identity, so a requisition the
    employer renames stays one record (#51).

50. **Posting facts have one extractor, and the shortlist classifies on
    them before it ranks.** `services/posting_facts.extract` reads the
    cohort, degree levels, graduation window, start window, work
    arrangement (state / commuting restrictions, Maine eligibility) and the
    authorization sentences, each with its excerpt; stored as
    `Job.posting_facts` by `score_job`, extracted on the fly (cached) for a
    row scored before it existed. `eligibility.assess_timing` uses the same
    facts, so the gate and the shortlist cannot disagree. User brief
    2026-11-30 — four classes, decided before fit or freshness:
    `confirmed` (graduation window includes May 2027 and the degree fits),
    `likely` (explicit 2027 cohort, or a later 2027 cohort, details
    missing), `early_career` (junior / associate / Engineer I or <=2 years
    required, with `SHORTLIST_STRONG_SKILLS` core skills) and `conflict`
    (December 2026 grads only, a start before June 2027, an OPT exclusion,
    citizenship ... — shown with the quote, never silently dropped). June
    compatibility is claimed only when the stated start window supports
    it; otherwise "Start date unknown". A verified posting naming a 2027
    cohort stays visible past the 7-day window. Generic "we do not
    sponsor" is `future_sponsorship: not_offered` with the exact words and
    leaves OPT / STEM OPT at their own (usually unknown) states; employer
    history (LCA, E-Verify list) is shown, never scored.

51. **A material change is recorded, never mistaken for a new find.**
    `services/changes.detect` compares an incoming listing with the stored
    row only on an identifier match (`STRONG_MATCHES`) from a source at
    least as authoritative: title, location, cohort, graduation / start
    windows, work arrangement and authorization wording. A new posting
    date alone is not a change and never moves `first_seen` or
    `last_material_change_at`. Neither is a location reformatting
    (`changes.location_changed`): a "(Hybrid)" label dropped, or one
    worksite restated as an address naming the same city — six of the
    first live run's 13 changes were these. Another state, another city or
    a site added still is. Changes go to `JobChange` (last
    `JOB_CHANGE_HISTORY_LIMIT` per job), the job is rescored, any conflict
    the change introduces is written on the row, and an applied job gets
    an additive `posting_change` `ApplicationEvent` — its status, notes and
    earlier events are never touched. Unacknowledged changes on applied
    jobs are `change_alerts` on Today until dismissed
    (`POST /api/changes/<id>/ack`); the history stays.

52. **First results come from a fast lane, and coverage is reported
    beside the speed.** `scrape_all` checks links *during* the run: each
    stored batch's new rows that the shortlist would place are verified on
    a small pool (`VERIFY_INRUN_BUDGET`, best class first) and written on
    the storing thread; a link verified recently is reused. The ATS
    fan-out reads boards ranked by past eligible yield (`_board_rank`),
    yields `FAST_BOARDS_DONE` once Greenhouse / Lever / Ashby finish, and
    relays held behind the employer boards are released then — Workday
    tenants keep running under the source deadline, and an employer date
    later replaces a relayed one (#38). `AtsBoardScraper.prepare` hands the
    Workday known-URL map over on the main thread; inside the worker it had
    silently been empty. Each run persists `first_result_seconds`,
    `first_verified_seconds`, `first_shortlist_seconds` and `coverage_json`
    (failed / timed out / disabled sources). A source that stores nothing
    while its adapter reports a failure (every The Muse page 403, Foorilla
    403, Freehire's format change) is `failed`, not `empty`.
    `scripts/refresh_benchmark.py` records / replays every HTTP response
    at the `requests` transport so two code versions are timed on the same
    bytes. `--convert-tape` indexes a recording into SQLite so a replay
    reads responses on demand (the pickled tape is one object and a 459 MB
    one got a replay killed for memory), and `--judge RUN_DB` scores every
    version's run with *this* checkout's shortlist — the in-run watcher
    asks the code being timed, so two versions would otherwise each be
    judged by their own rules.

53. **A relay's click-through link is stored, labelled, and never
    fetched.** Freehire's API stopped returning employer URLs (2026-11-30:
    274 of 308 rows had only `freehire.me/api/v1/go/...`). Such a row keeps
    that link as given (minus `?src=`), it is a relay link
    (`RELAY_APPLY_URL_MARKERS`), `verify_url` never requests it
    (`UNCHECKED_LINK_PATTERNS` — the redirect counts as an application on
    their side) and Apply waits on the employer's posting, read through
    `source_upstream_id` (#38). A row with no link at all is still rejected.

54. **Experience is judged against the profile, in the posting's words.**
    User brief, 2026-11-30. `experience.requirement_evidence` is the one
    extractor (eligibility's `experience` check and the shortlist both read
    it): `eligible` (0, 0-1, 0-2, a master's path with 0 years -- Medtronic's
    "OR Master's degree with a minimum of 0 years" -- or no numeric minimum,
    with what qualifies quoted), `exception` (a stated minimum the posting
    relaxes: KISS's "strong recent graduates with relevant internships
    considered"), `review` (a hard 1+ minimum, or "professional experience"
    with no number and nothing said about internships), `excluded` (a hard 2+
    minimum with no alternative, whatever the title -- Junior, Associate,
    Engineer I, MTS) and `unverified` (no text, or contradictory figures).
    Preferred years only rank. Workday's "Minimum Years of Work Experience:
    2" field is read (The Home Depot was "no requirement"), requirement
    sentences are never truncated at 400 characters and a hyphen between two
    numbers is a range, not a bullet. `excluded` is screened out of the
    shortlist as `experience_minimum` and held at REVIEW by the gate -- never
    SKIP. "Unrestricted U.S. work authorization" is a refusal, not an unclear
    mention (it was shadowed by the generic "work authorization" rule). It
    stays a *soft* refusal -- a hard block would make the rescore hide the
    row -- and scoped "for the duration of employment"
    (`AUTH_DURATION_SCOPE_PATTERN`, Medtronic) the shortlist shows it as the
    quoted conflict `unrestricted_authorization`, never on the main list.
    Spelled-out ranges take their floor ("Two to three years" is 2, not 3).

55. **The employer button needs a verified destination, not an HTTP 200.**
    `services/apply_link` sets `apply_link_status` / `employer_apply_url` /
    `apply_link_kind` only after the employer's own ATS record (or, with no
    record, the page itself) shows the employer, the requisition (title, and
    the requisition number when both sides publish one), that it is accepting
    applications (listed, `canApply` / `isListed` not false, deadline not
    passed) and an application path. `application_url_status` stays the
    page-level check the lifecycle reads. Kinds: `application_form`
    ("Apply on employer site": Greenhouse posting, Lever `/apply`, Ashby
    `/application`) and `employer_posting` ("Open employer posting": Workday,
    Oracle, custom sites). A relayed listing is resolved through its upstream
    reference (Greenhouse / Lever / Ashby `board:id`, Workday
    `tenant.wdN.../Site:/job/...`, Oracle `host/site:id`, SmartRecruiters
    `Company:id`) to the URL the employer's record publishes, or to an
    employer-sourced row with the same employer, title and location -- never
    assembled (#5). A relay redirect that records a visit (#53) is never
    fetched or linked. Not found reads "Employer application link unverified"
    and keeps the source listing. A timeout keeps the last status, sets
    `retry_pending` and is re-checked after `RETRY_AFTER`. `GET
    /api/shortlist` renders stored results and starts a background batch
    (`APPLY_LINK_CHECK_BUDGET`) for its cards; the page polls
    `/api/shortlist/link-checks` and re-reads. Opening the link never marks a
    job applied.
56. **A metered API call is counted before it is sent, and unknown usage is
    not permission.** `services/api_quota.QuotaGate.take()` runs inside
    `BaseScraper.safe_get` (every attempt, the SSL retry included) and
    reserves the call in a write transaction against `api_quota_usage` (one
    row per provider per UTC day; day / billing-cycle / lifetime usage are
    sums). Failed requests and crashes therefore over-count, never
    under-count, and concurrent runs or processes serialize on SQLite's write
    lock. Unset required limits (`Config.API_QUOTAS[...]['required']`) mean
    *no requests* and the Sources page says `Quota not configured`; an
    exhausted limit or a 429 pause says `Quota reached` -- both distinct from
    Disabled and Failing. `<P>_QUOTA_USED_BEFORE` seeds known prior use once
    and only ever raises it. A 401/403/429 stops the run's remaining calls.
    Manual runs are capped by `<P>_MANUAL_RUN_CALLS`; a persisted cursor
    rotates searches so a small budget covers different ones. Adzuna and
    JSearch results must also pass `ats_scraper._title_relevant`
    (`TITLE_GATED_SOURCES`): keyword search matches words anywhere in an ad.

## Architecture (services/)

- `services/ranking.score_job(...)` is the single scoring entry point; it returns a `result` dict consumed by `apply_to_model(job_model, result)`.
- `services/rescore.py` is the single **re**scoring path — the CLI script, the app's startup task, and any backfill all go through `rescore_jobs`. Adding a scored field means adding it to `needs_rescore` too, or existing rows silently keep NULL.
- `services/briefing.py` — `today_rank_score` (Today's ordering: freshness × relevance × actionability, deliberately *not* `ORDER BY final_score`), `realistic_filters` (age measured on `date_posted` against a cutoff computed now), `source_metrics` (per-source health covering every registered source, not just ones that ran).
- `services/maintenance.py` — `refresh_freshness`, `backfill_seen_timestamps`, `live_freshness`.
- `services/lifecycle.py` — canonical `ACTIVE`/`CLOSED`/`STALE`/`NEEDS_VERIFICATION`; `refresh_lifecycle` rebuilds the stored column.
- `services/source_health.py` — enablement + health labels. `STATUS_EMPTY` ("ran, found nothing") is deliberately distinct from `STATUS_DISABLED` and `STATUS_FAILED`. A registry entry's `unavailable` reason (The Muse: public API retired, 2026-12) disables a source whatever its switch says. Keyed adapters (Adzuna, JSearch) report 401/403/429 through `failure_message()` naming the env var, and set `self.secrets` so `BaseScraper.redact` scrubs key values from logs and `SourceRun` messages.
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
- `services/posting_facts.py` — `extract` (cohort / degree / graduation and start windows / work arrangement / authorization excerpts), `graduation_fit`, `start_fit`, `degree_fit`, `material_view` (#50).
- `services/changes.py` — `detect`, `record`, `conflict_for`, `note_on_application` (#51). `JobChange` model; `GET /api/jobs/<id>/changes`, `POST /api/changes/<id>/ack`.
- `scripts/refresh_benchmark.py` — `--record` / `--replay` a refresh against a DB copy, `--today URL` to time the Today page (#52).
- `services/apply_link.py` — `check` / `apply_result` / `summary` / `needs_check` / `start_background` (#55): the verified employer destination behind the Apply button.
- `services/shortlist.py` — `build_shortlist` (the actionable shortlist, see #47, classes #50), `screen` (first exclusion reason), `authorization_fields` (three OPT / STEM OPT / sponsorship fields), `shortlist_candidate_ids` (what verification checks first).
- `services/industry.opportunity_pool_query` / `opportunity_from_jobs` — the industry radar scans the pool once with only the columns it aggregates. One full-row query per industry made `/api/briefing` take ~8s on a 4k-row pool (now ~1s); `industry_opportunity` keeps its signature for per-job callers.

## Scrapers

- `Config.FULL_FEED_SOURCES` lists boards that ignore the keyword argument and return one full feed (`remoteok`, `arbeitnow`, `themuse`). The manager fetches these **once** per run and filters locally via `_filter_by_keywords`. Looping keywords re-downloaded the same payload 12× — The Muse alone took >10 minutes. **Remotive is not in this list**: it passes the keyword to the API as a server-side `search` param, so one keyword-less call returns a narrower set.
- `scrape_source` returns `status` / `rejected_breakdown` / `duration_seconds`; `_record_source_run` persists them. One source failing never stops the run.
- `_filter_and_score` sets `self._last_rejections` — a per-reason counter the Scraper page reads.
- `scrapers/foorilla_scraper.py` reads foorilla.com's **public hiring pages**, not its API. The documented REST API (`/api/v1/`, see `/api/llms.txt`) returns `401 Unauthorized` without an `Api-Key`, and a key needs a paid PRO+ subscription; the CSV/JSON export at `/hiring/jobs/latest/export/` 302s to `/account/` with "Subscribe to PRO to access this feature". `robots.txt` allows `/hiring/jobs/`; it disallows `/hiring/companies/` and `/hiring/jobs/*/apply/`, and this module touches neither — `application_url` points at the public detail page, which carries the Apply button. Anonymous depth is capped at 1 page (50 listings; page 2 is "Continue browsing with PRO" since 2026-12) by the site itself, not by us. The scraper sends an honest `JobTracker/1.0` User-Agent: a Chrome UA that runs no JavaScript gets a cookie-challenge 403. Never execute or replay that challenge.
- Foorilla behaves like a full-feed source: `search_jobs` ignores its `keyword` argument, `scrape()` does one bounded pass and then budgeted detail fetches (`FOORILLA_DETAIL_BUDGET`). Its US gate (`is_us_location`) is deliberately conservative — a bare "Remote" is not evidence of a US worksite, and an ambiguous "Lexington County" is left out rather than assumed. Its counters surface through `health_summary()` / `failure_message()` like the ATS scraper's.

- `dedupe.workday_requisition_key` treats one Workday tenant + requisition as one job across career sites (`/WFMathpe` vs `/Jobsathpe`, `_1203341` vs `_1203341-1`); relays name the employer inconsistently, so the company+title key alone missed it. `AUTH_BLOCKING_PATTERNS` `itar` is word-bounded — the bare form matched "mil*itar*y" in EEO text and hid 35 rows.
- `scrapers/freehire_scraper.py` calls Freehire's keyless `GET /api/v1/jobs/search`, one request per discovery term (capped by `FREEHIRE_MAX_QUERIES`), title-only, `countries=us`, `employment_type_exclude=...` (never `employment_type=full_time` or `visa_sponsorship=true`, which drop unclassified rows). Retries only timeouts/connection errors/429/5xx with capped backoff; every term failing raises so the run records `failed`. There is no response cache by design (#31). Rows relayed from other job boards (`AGGREGATOR_UPSTREAMS`) are skipped. Its US gate needs Freehire's `countries` **and** no `location_pref.non_us_evidence` — Freehire's facets resolve some state codes as countries.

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
