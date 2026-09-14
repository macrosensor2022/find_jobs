# FindJobs V2 — Repository Audit & Implementation Plan

**Audit date:** 2026-09-10
**Auditor pass:** Phase 1 (no code changes)
**Baseline:** commit `88fe645`, 356 tests passing / 5 skipped, 809 jobs in `instance/jobs.db`

---

## 0. Executive summary

The existing application is **not** a basic job scraper. It is a mature,
well-documented, single-lane **Data Engineering / Analytics** command center with
most of V2's *plumbing* already built to a high standard: honest freshness,
apply-URL verification, cross-source dedupe, source-health isolation,
application tracking, sponsorship evidence, industry classification, and a
3-hourly scheduler.

The V2 spec does **not** require rebuilding that plumbing. It requires
**widening the funnel** it feeds. Today the funnel is deliberately narrow, and
three hard-coded gates actively reject the majority of what V2 asks for.

The headline problem is not staleness *per se* — it is **starvation**. The
pipeline discovers ~380 jobs per run and accepts **0–14**. Because almost
nothing new enters, the dashboard is dominated by whatever was ingested weeks
ago, which is what surfaces to the user as "old jobs".

---

## 1. Current architecture (as built)

```
                        Config.SEARCH_KEYWORDS (22, data-only)
                        Config.TARGET_LOCATIONS
                                    │  (flat cross-product, truncated to 12 kw)
                                    ▼
  9 live source adapters ──► JobScraperManager.scrape_source
  (github_newgrad, ats,           │
   greenhouse/lever/ashby,        ├── per-source try/except  (failure isolated)
   remoteok, themuse,             ├── FULL_FEED_SOURCES fetched once, filtered locally
   remotive, arbeitnow,           └── SourceRun record per source
   adzuna*, jsearch*, linkedin†)
                                    ▼
                        BaseScraper.create_job_dict   (normalization)
                                    ▼
                     _filter_and_score  ──► GATE A: SCRAPE_MAX_AGE_DAYS (14d)
                                       ──► GATE B: score_job → match.eligible
                                       ──► GATE C: candidate_match >= min_match_score
                                    ▼
                        services/dedupe.py  (stable id → URL → fingerprint)
                                    ▼
                              SQLite (jobs table, 100+ columns)
                                    ▼
        services/ranking.score_job ──► match · opportunity · quality · priority
                                       role_family · industry · golden · skill_gaps
                                    ▼
                        services/verification.py  (apply-URL check)
                                    ▼
          services/briefing.py ──► GATE D: realistic_filters
                                   GATE E: BRIEFING_MAX_ROLE_TIER
                                    ▼
                    Flask API ──► Today · Jobs · Applications · Insights · Scraper
```

\* Adzuna / JSearch: no API keys present — correctly reported `disabled`.
† LinkedIn: switched off by default (slow).

### What is genuinely good and must be preserved

| Component | Why it stays |
|---|---|
| `services/freshness.py` | Age computed from `date_posted` against *now*, never invents a date |
| `services/maintenance.py` | Rebuilds derived freshness columns; `live_freshness` on read |
| `services/verification.py` | 6 distinct URL states; only `verified` enables Apply |
| `services/dedupe.py` | Source-priority merge, keeps alternate source URLs |
| `services/source_health.py` | `disabled` ≠ `empty` ≠ `failed`, each with a reason |
| `services/application_sync.py` | `Application` canonical, job fields derived |
| `services/rescore.py` | Single rescoring path shared by CLI / startup / scheduler |
| `backend/scrape_state.py` | One process-wide scrape slot; UI and scheduler cannot collide |
| `_merge_duplicate` | Rediscovery moves `last_seen` only — never `first_seen` |
| Test suite | 356 hermetic tests, sockets blocked, isolated DB |

The invariants in `AGENTS.md` are real, enforced, and encode fixed bugs. **V2
must not regress any of them.**

---

## 2. Identified problems (evidence-backed)

### P1 — The role classifier hard-rejects V2's primary career families ⚠️ CRITICAL

`Config.ROLE_AVOID` contains literal entries for the roles V2 makes primary:

```python
'software engineer', 'backend engineer', 'back-end engineer', 'back end engineer',
'full stack', 'fullstack', 'full-stack', 'devops engineer',
'site reliability', 'sre ', 'security engineer', 'growth engineer',
```

`services/role_classifier._ROLE_ANCHORS` reinforces it with a data-only anchor
set (`data, analytics, bi, etl, sql, warehouse, ml, …`) and an explicit code
comment: *"Pure SWE/backend/growth titles without a data anchor never
overlap-match."*

**Measured, scoring real V2-target postings through the live engine:**

| Title | tier | avoid | eligible | match |
|---|---|---|---|---|
| Software Engineer I | None | **True** | **False** | 46 |
| Backend Software Engineer | None | **True** | **False** | 46 |
| DevOps Engineer | None | **True** | **False** | 46 |
| Cloud Engineer | None | False | True | 48 |
| Business Systems Analyst | None | False | True | 50 |
| AI Engineer | 3 | False | True | 51 |
| Machine Learning Engineer I | 3 | False | True | 52 |
| Data Engineer I | 2 | False | True | 54 |

Three of V2's target families are **hard-dropped before storage**. The rest
score 48–54, which is below `STRONG_MATCH_MIN` (75) — so even a perfect
early-career AI role at a manufacturer never reads as a strong match.

### P2 — Two more gates exclude the surviving families from the dashboard

- `services/briefing.realistic_filters` requires `Job.role_tier.isnot(None)`.
  Cloud Engineer and Business Systems Analyst classify to `tier=None`, so they
  are invisible on Today **and** on the Jobs list.
- `Config.BRIEFING_MAX_ROLE_TIER = 2` excludes tier 3 — which is exactly where
  AI Engineer, ML Engineer and NLP Engineer live.

Net effect: of the eight target roles above, **one** (Data Engineer I) can
reach the default dashboard.

### P3 — Pipeline starvation is the real cause of "stale results"

Last six runs (`search_run` table):

| run | trigger | discovered | **accepted** | duplicates | rejected |
|---|---|---|---|---|---|
| 71 | manual | 382 | **14** | 131 | 237 |
| 70 | manual | 384 | **0** | 142 | 242 |
| 69 | manual | 384 | **4** | 138 | 242 |
| 68 | scheduled | 379 | **0** | 136 | 243 |
| 67 | scheduled | 379 | **0** | 137 | 242 |
| 66 | scheduled | 367 | **0** | 125 | 242 |

**Four of the last six runs stored zero new jobs.** The `ats` source alone
discovered 190 and accepted 0 (168 rejected) — that is P1 rejecting SWE titles
at the ATS boards.

Consequence, current DB contents by posting age:

| Bucket | Jobs | Share |
|---|---|---|
| NEW (0–7d) | 61 | 7.5% |
| RECENT (8–14d) | 62 | 7.7% |
| AGING (15–30d) | 416 | 51.4% |
| STALE (30d+) | 270 | 33.4% |

**85% of stored jobs are older than 14 days.** Nothing is fabricated and
freshness is labelled honestly — the problem is that the fresh set is tiny
because intake is choked, and there is no retention policy retiring the rest.

### P4 — Specific sources are injecting or holding stale data

Age of a posting *at the moment it was first ingested*:

| source | jobs | avg age at first_seen | max |
|---|---|---|---|
| `ashby` | 7 | **98.8 d** | **228 d** |
| `github_newgrad` | 320 | **24.5 d** | 87 d |
| `github_intern` | 171 | 20.0 d | 80 d |
| `remoteok` | 44 | 5.2 d | 9.8 d |
| `themuse` | 8 | 5.8 d | 17.3 d |
| `linkedin` | 177 | 2.9 d | 7.1 d |
| `greenhouse` | 66 | 1.0 d | 44.2 d |
| `arbeitnow` | 8 | 0.7 d | 1.1 d |

- **Ashby's postings are genuinely old, and the date mapping is correct.**
  `publishedAt` is a real ISO timestamp (verified live against the Ramp board),
  so nothing is fabricated. Ashby simply keeps postings open for months. The
  7 stored Ashby rows were all first seen 2026-08-25/28, *before* the ingest
  age gate was effective — the gate works now (see below).
- **The 14-day ingest gate IS firing.** `source_run.rejected_breakdown` for the
  `ats` source shows `too_old: 31–35` per run, so stale intake is being
  rejected correctly. This corrects an earlier reading of this audit.
- **The dominant rejection is eligibility, not age.** For the `ats` source:
  `ineligible: 133` vs `too_old: 35` vs `below_min_score: 0` out of 190
  discovered. `ineligible` is `match.eligible == False` — i.e. **P1**. The
  Ashby titles being dropped are literally
  `Software Engineer, Forward Deployed AI`, `Applied AI Engineer`,
  `Software Engineer, Data Platform` — exact V2 targets.
- **`github_newgrad` is the largest source (320 jobs) and the stalest** —
  average 24.5 days old on arrival. Its descriptions are also stubs, so those
  jobs carry provisional scores.
- `linkedin` supplied the freshest intake (2.9 d) but is disabled; its 177
  stored rows are now all ≥18.8 days old with nothing replacing them.

### P5 — 5 of 16 configured ATS boards are dead; nothing detects it

Live check of every slug in `Config.ATS_BOARDS`:

| Board | Result |
|---|---|
| greenhouse/shopify | **HTTP 404** |
| **lever/netflix** | **HTTP 404** — the only Lever board configured |
| greenhouse/fidelity | **HTTP 404** |
| greenhouse/wayfair | **HTTP 404** |
| greenhouse/chewy | **HTTP 404** |
| greenhouse/hubspot | HTTP 200, **0 jobs** |
| greenhouse/indeed | HTTP 200, **0 jobs** |
| 9 others (toast, cloudflare, twilio, datadog, stripe, airbnb, duolingo, dropbox, ashby/ramp) | OK |

Source health tracks *runs*, not *board validity*. A 404 board contributes 0
jobs inside a source that reports `success`, so the failure is invisible. The
Lever adapter is effectively untested against live data.

### P6 — The board list is the opposite of V2's industry & location strategy

All 16 boards are large tech/consumer employers in Boston, NYC, Austin,
Pittsburgh or Remote. There are **zero** manufacturing, medical-device,
animal-health, insurance, utility, aerospace or laboratory employers, and
**zero** employers in Maine, Wisconsin, Iowa, Ohio, Michigan, Indiana,
Nebraska or the Dakotas. V2 §6/§7 target precisely what is missing.

### P7 — No automated discovery matrix

`backend/scheduler.py` runs `Config.SEARCH_KEYWORDS[:12] × Config.TARGET_LOCATIONS`
— a flat keyword list, truncated to 12, all data-only. There is **no**
career-family × industry × location combination engine (V2 §20) and **no**
per-family query-variant generation (V2 §21). Confirmed absent: no
`itertools.product` over families/industries/locations anywhere in the repo.

### P8 — Taxonomy gaps vs. spec

| V2 requirement | Current state |
|---|---|
| 7 career families (§3) | 8 families, **all data-flavoured** — `DATA_ENGINEERING, ANALYTICS_BI, CLOUD_DATA, DATA_AUTOMATION, AI_DATA, DATABASE_SQL, DATA_QUALITY, OTHER`. No Software Engineering; AI and ML collapsed into one `AI_DATA`; `CLOUD_DATA` is cloud-*data*, not Cloud/Infrastructure |
| Multi-family classification (§4) | Single `role_family` string column — no secondary family |
| ~37 industries (§6) | 24 (`9 core + 15 under-the-radar`). Missing: Medical Devices, Animal Health, Laboratory/Diagnostics, Utilities, Rail, Ports, Maritime, Shipbuilding, Packaging, Paper/Pulp, Metrology, Testing/Inspection, Higher-Ed Research, Building Materials, Waste Management |
| Location groups (§7) | Flat `TARGET_LOCATIONS` + `PREFERRED_STATES`; **`EXCLUDED_STATES = ['CA','WA','OR']`**. No grouped small-market config (Maine/Wisconsin/Iowa/… cities) |
| Freshness buckets NEW/RECENT/AGING/STALE (§11) | 6 finer buckets (`hot/fresh/recent/aging/old/stale`) on 6h–14d thresholds. No 15–30d "aging" or 30d+ "stale" boundary as specified |
| Lifecycle `status` ACTIVE/CLOSED/STALE/NEEDS_VERIFICATION (§10) | Spread across `verification_status`, `application_url_status`, `is_expired` — no single canonical column |
| Hidden Role **Score** (§15) | Boolean `hidden_fit` only — no score |
| Discovery Score (§15) | **Absent entirely** |
| 5 priority bands (§17) | 4 bands: `APPLY NOW / APPLY / WATCH / SKIP`. Spec wants `APPLY NOW / HIGH PRIORITY / REVIEW / LOW PRIORITY / SKIP` |
| Tracker statuses (§19) | 12 statuses, missing `RESUME READY` and `ONLINE ASSESSMENT`; spec's `DISCOVERED` = current `NEW` |
| Workday source (§9) | **No adapter.** `dedupe.SOURCE_PRIORITY` references `workday` and `smartrecruiters`, but nothing produces them |
| Embeddings / LLM for semantic matching (§24) | **No LLM or embedding usage at all.** No dependency, no key, fully deterministic |

### P9 — Minor / hygiene

- `services/priority.competition_signal` has a dead assignment:
  `source = applicant_count_source = (source_feed or 'source')` — `source` is
  then unused and the parameter is shadowed.
- `data/` holds LCA + E-Verify spreadsheets that are never loaded, so
  sponsorship is `unknown` for nearly every job (documented limitation).
- Root clutter: `2b0c87e.patch`, `readme_update.patch`, `patches/`,
  `check_jobs.py`, untracked `scripts/_check_freshness.py`, `scripts/_diag_fresh.py`.
- `github_intern` holds 171 internship rows in a full-time-only product.

---

## 3. Root-cause summary

> The system was built as a **high-precision, single-lane Data Engineering
> filter**. Every layer — keywords, role anchors, avoid list, tier gate,
> briefing tier cap, ATS board list — is tuned to that one lane. V2 asks for a
> **seven-family, multi-industry, multi-market discovery engine**. The
> plumbing generalizes; the *taxonomy and gates do not*.

Fixing staleness therefore is **not** primarily a freshness-logic problem
(freshness logic is already correct and honest). It is:

1. Widen the taxonomy so target jobs are eligible at all (P1, P2, P8).
2. Feed it a real discovery matrix instead of 12 data keywords (P7).
3. Point it at employers and markets where the jobs actually are (P5, P6).
4. Fix the per-source date bugs and add retention (P4).

---

## 3a. Implementation status

| Phase | State | Evidence |
|---|---|---|
| 1 — Audit | **Done** | This document |
| 2 — Data pipeline | **Done** | `services/lifecycle.py`, board diagnostics, `scripts/verify_ats_boards.py`; 31 new tests |
| 3 — Career engine | **Done** | `config/careers.py`, `config/industries.py`, `config/locations.py`; 55 new tests |
| 4 — Matching | **Done** | `services/hidden_role.py`, `services/discovery_score.py`, five bands, calibration reviewed; 86 new tests |
| 5 — Dashboard | **Done** | `services/dashboard.py`, `/api/dashboard`, `/api/config/careers`, 10 new filters, extended cards; 66 new tests |
| 6 — Automation | **Done** | `services/discovery.py`, `services/enrichment.py`, 34 verified boards, Workday support; 73 new tests |
| 7 — Testing | Ongoing | 838 passing / 5 skipped (baseline was 356) |

### Phase 2 results

* `services/lifecycle.py` — canonical `ACTIVE`/`CLOSED`/`STALE`/`NEEDS_VERIFICATION`,
  computed against *now* on every read (`Job.live_lifecycle_status()`), rebuilt
  at startup, post-scrape and from `rescore_all.py`.
* Live database after migration: **23 ACTIVE, 7 CLOSED, 270 STALE,
  509 NEEDS_VERIFICATION**. The 277 CLOSED/STALE rows are retained and hidden
  from default views.
* Per-board ATS diagnostics: a 404 slug now reports into `SourceRun.message`
  even when the run succeeds. The 5 dead slugs were removed after verifying all
  four platforms return 404 for them; **no replacement slug was invented**.
* 3 verified-live Lever boards added (palantir/spotify/matchgroup), so the
  Lever adapter has live coverage for the first time. All **14/14 boards
  reachable**.
* Ashby's `publishedAt` mapping was verified **correct** — it genuinely lists
  months-old postings. Pinned by a regression test rather than "fixed".

### Phase 3 results

* Seven families replace the eight data-only ones. All 8 previously measured
  target roles are now eligible; `Senior` and `Intern` correctly are not.
* `ROLE_AVOID` no longer blocklists `software engineer`, `backend engineer`,
  `full stack`, `devops engineer` or `site reliability`. Seniority is handled
  as a *level* problem so the reason shown to the user is accurate.
* Classifier anchors are derived from the taxonomy, so they cannot drift.
  `role_tier` NULLs on the live data fell from **314 to 198 of 809**.
* Industries: **24 → 44**, with all 20 sectors §6 names that were missing.
  Match order made deterministic (it iterated a `set` before) and tiered so
  specific sectors beat generic ones — 15/15 target sectors classify correctly.
* Locations: flat list → **24 grouped markets, 127 discovery locations**.
  `EXCLUDED_STATES` no longer blanket-excludes CA/WA/OR.
* Live data now populates **all seven families** (DE 88, BI 79, ML 51, SWE 37,
  AI 22, DB 1, Cloud 1) where SWE and Cloud were structurally impossible.
* Hidden-role detection now requires two *substantive* signals; "some
  reporting in excel" on an Office Coordinator posting was being flagged as a
  hidden data role.

---

### Phase 4 results

**Formula (unchanged where it was already right).**

```
candidate_match = weighted(skills .30 | responsibilities .25 | experience .15
                           | education .10 | role .10 | location .05
                           | authorization .05)          [UNCHANGED]
opportunity     = weighted(freshness .25 | sponsorship .20 | role_priority .15
                           | company .10 | location .10 | accessibility .10
                           | experience_difficulty .10)  [UNCHANGED]
final_score     = (0.70*match + 0.30*opportunity) * quality_multiplier
                                                         [UNCHANGED]
                  ^ hidden_role and discovery are deliberately NOT in this

hidden_role     = weighted(title_mismatch .35 | responsibility_overlap .30
                           | transferable_skills .20 | career_pathway .15)
                  = 0 whenever the title names its own discipline      [NEW]
discovery       = weighted(source_directness .30 | title_obviousness .25
                           | source_breadth .20 | industry_obscurity .15
                           | market_obscurity .10)                     [NEW]

priority        = 0.60*match + 0.25*opportunity + 0.15*quality
                  + freshness(<=3) + early_career(<=2) + competition(+/-4)
                  + hidden_role_bonus(<=6) + discovery_bonus(<=4)      [NEW]
                  where both new bonuses are 0 if match < 55
bands           = APPLY NOW >=80 | HIGH PRIORITY >=65 | REVIEW >=45
                  | LOW PRIORITY >=30 | SKIP <30                       [NEW]
```

**Calibration: `MATCH_WEIGHTS` deliberately left unchanged.** The plan's goal
was "a strong early-career fit in any of the seven families can reach 75+".
Measured with realistic descriptions, all seven already do: SWE 93, AI 94,
ML 86, DE 95, DB 92, BI 88, Cloud 86. The earlier "~55" reading was an
artifact of test descriptions under `MIN_DESCRIPTION_CHARS` (200) triggering
the honest thin-description clamp. Re-weighting a correctly calibrated engine
would have been unjustified churn.

The real compression is a **data** problem, not a weights problem: 253 of 279
visible jobs (90%) have descriptions too thin to check requirements, so all
five text-dependent dimensions clamp to 50 and the score is pinned to
`42.5 + 0.10*role + 0.05*location` — a 53-58 band. Inflating that would
fabricate confidence. Instead `match_confidence` is now persisted and served
(258 low / 11 medium / 10 high), so the compression is visible rather than
unexplained, and Discovery gives the compressed jobs a legitimate tiebreaker.

**Live effect** (809 jobs rescored, 279 visible):

| signal | before | after |
|---|---|---|
| hidden_role | not computed | med 0, p90 59, max 83 (28 jobs > 0) |
| discovery | not computed | min 27, med 46, p90 60, max 84 |
| application_priority | med 57, max 86 | med 59, max 94 |
| bands | WATCH 201 / APPLY 70 / APPLY NOW 8 | REVIEW 235 / HIGH PRIORITY 27 / APPLY NOW 17 |

**Two bugs found and fixed by the new tests**, both in Phase 4 code:

1. Hidden Role and Discovery each derived "is this title obvious" locally and
   disagreed — section 5's flagship example ("Business Systems Analyst") came
   out obvious for one and obscure for the other. Now one authority,
   `role_family.title_is_obvious`.
2. That authority was a 31-entry hand list missing 51 of the 121 taxonomy
   titles, so "AI Research Engineer" scored 92/100 as a hidden role. Replaced
   with a rule derived from discipline words, so adding a family title cannot
   silently create a false hidden role. Hidden-role count fell 40 -> 28.

---

### Phase 4 calibration (approved 2026-09-10)

Diagnosis: the five text-dependent match dimensions hold 0.85 of the weight
and all clamp to 50 when a posting has no usable description, so the score
collapses to `42.5 + 0.10*role + 0.05*location` — a 53-58 band. **132 of 279
visible jobs scored exactly 58**, and 253 (90%) had no usable description.
Cause is source-bound: 123 LinkedIn rows have *empty* descriptions, 129
github_newgrad rows carry ~100-char metadata stubs, and only 24 Greenhouse
rows have real text. `authorization` was dead across the whole pool (single
value 50, 5% of the weight).

Rejected: renormalizing match over measured dimensions (263/279 would reach
75+), and renormalize-plus-cap (moves the pile-up from 58 to 74 rather than
dispersing it). No reweighting can manufacture ranking information that the
descriptions do not contain.

Shipped instead — `MATCH_WEIGHTS` unchanged, ranking adapts:

```
measured_weight = share of match weight actually observed
                  0.15 no description | 0.20 +sponsorship evidence
                  0.95 real description | 1.00 +sponsorship evidence

priority, confident   (mw >= 0.50):
    0.60*match + 0.20*opportunity + 0.10*quality + 0.10*freshness
priority, low conf    (mw <  0.50):
    0.35*match + 0.20*opportunity + 0.10*quality + 0.25*freshness
    + 0.10*discovery
both + freshness step(<=3) + early_career(<=2) + competition(+/-4)
     + hidden_role bonus(<=6, gated at match >= 55)

honesty floor: confident=False cannot land below REVIEW
bands: APPLY NOW >=80 | HIGH >=68 | REVIEW >=56 | LOW >=46 | SKIP <46
```

Measured effect, shipped Phase 4 -> calibrated (279 visible):

| | before | after |
|---|---|---|
| candidate_match | 53-90, med 58, 21 distinct | 53-93, med 58, 21 distinct (unchanged by design) |
| application_priority | 51-94, med 59, 35 distinct | 41-92, med 45, 39 distinct |
| bands | REVIEW 232 / HIGH 30 / APPLY NOW 17 | REVIEW 256 / HIGH 17 / APPLY NOW 6 |
| LOW / SKIP | 0 / 0 (unreachable thresholds) | 0 / 0 (withheld by the floor) |

The real gain is not distinct-value count but *meaningful* ordering of the
provisional pool, which previously ignored posting age entirely:

| posting age | n | priority range |
|---|---|---|
| < 1 day | 1 | 70 |
| 1-3 days | 11 | 61-71 |
| 3-7 days | 11 | 52-67 |
| 7-14 days | 35 | 46-57 |
| 14-30 days | 278 | 35-53 |

The top bands are now occupied almost exclusively by postings we actually
read: all 6 APPLY NOW and 15 of 17 HIGH PRIORITY are assessable jobs.

---

### Phase 4 corrections (2026-09-10)

**1. The confidence clamp became symmetric.** It guarded only the negative
bands, so two provisional postings were sitting in `HIGH PRIORITY` — reached
on freshness and opportunity alone, with no check of requirements, skills or
seniority. A provisional posting now renders as `REVIEW` in both directions;
the numeric priority score is unchanged and still orders the list.
`priority.clamped_band` reports when the clamp fired.

**2. Token/phrase-aware matching replaced substring matching.** The decisive
case: every `github_newgrad` stub description contains "Source list:
SimplifyJobs GitHub", and `'git' in text` matched it — so 16 visible postings
classified as Software Engineering purely because of their own metadata. Other
false positives: `ssis` in "assistant", `aws` in "laws", `rag` in "average".

Across the whole table **191 rows had the wrong career family**, including
"General Cleaner Caribe Hilton" as Data Engineering, "HIGIENIZADOR DE CARROS"
as AI Engineering and "AP Accountant" as Data Engineering. All four matching
sites now use `text_utils.word_present`, which the repo already used for the
skills extractor.

The fix exposed a real taxonomy gap: 20 legitimately-targetable postings
("Data Science Analyst", "Data Analytics Engineering", "Data and AI
Engineering New Grad") had reached a family *only* through the bug and had no
matching title phrase of their own. Four phrases were added — `data science`,
`data analytics`, `analytics engineering`, `ai engineering` — restoring the
coverage without restoring the bug. Visible pool: 279 -> 259 (gap) -> 277.

Corrected family distribution:

| family | before | after | note |
|---|---|---|---|
| SOFTWARE_ENGINEERING | 37 | 21 | -16, the GitHub-stub false positives |
| ANALYTICS_BI | 79 | 88 | +9, "data analytics" titles |
| MACHINE_LEARNING | 51 | 57 | +6, "data science" titles |
| DATA_ENGINEERING | 88 | 88 | unchanged |
| AI_ENGINEERING | 22 | 21 | -1 |

Hidden-role positives fell 28 -> 12 as the spurious signals disappeared.
Candidate match, opportunity, discovery and final-score distributions are
unchanged; 809 rows retained, none deleted.

---

### Industry classification audit (2026-09-10)

A validation pass over the 268 classifications that survived the substring
fix. 40 (15%) were suspicious; **27 were left UNKNOWN** because the evidence
did not support any industry, and **13 were corrected**.

| industry | count | suspicious | after | disposition |
|---|---|---|---|---|
| TECHNOLOGY | 64 | 29 | 35 | 19 -> UNKNOWN, 7 -> FINANCE, 1 each -> INSURANCE / CONSULTING / TELECOM |
| FINANCE | 46 | 4 | 49 | 4 -> UNKNOWN; gained 7 from TECHNOLOGY |
| EDUCATION | 18 | 3 | 15 | 3 -> UNKNOWN ("Campus ..." titles at hedge funds) |
| MINERALS | 4 | 2 | 2 | 2 -> RETAIL ("data mining" at Toast) |
| MANUFACTURING | 6 | 1 | 5 | 1 -> UNKNOWN (Goodwill Industries) |
| MEDICAL_DEVICES | 1 | 1 | 0 | 1 -> HEALTHCARE (a hospital, not a device maker) |
| 28 others | 129 | 0 | 132 | clean |
| **classified** | **268** | **40** | **241** | |
| **UNKNOWN** | **541** | — | **568** | +27 |

Root cause was *genericness*, not length. Four signals were removed or
narrowed and two negative-context tables added:

* `internet` removed — "reimbursement to help offset internet costs" made
  **Allstate**, an insurer, a Technology company. It now classifies as
  INSURANCE.
* `saas` narrowed to phrases (`saas product` / `business` / `platform` /
  `company` / `subscription`) — bare `saas` matched skills lists such as
  "hr, recruiter, supervisor, consulting, assembly, saas, golang".
* `campus` removed — it means campus *recruiting*; it had made **Jump
  Trading** and **Two Sigma** Education employers.
* `payments` narrowed to `payment processing` / `payments platform` /
  `payments company` / `payments infrastructure` — bare `payments` matched
  Airbnb's "from trust to payments" boilerplate.
* `NEGATIVE_CONTEXTS`: `mining` excludes "data mining" (Toast);
  `bank` excludes "bank partnerships" (Acumentis).
* `NEGATIVE_COMPANY_CONTEXTS`: `industries` excludes "goodwill industries".
* Company keyword `medical` moved from MEDICAL_DEVICES to HEALTHCARE, so
  "Olympic Medical Center" is a hospital rather than a device manufacturer.

Short domain acronyms (`plc`, `hl7`, `lims`, `itar`, `reit`, `iiot`, `ltl`,
`bim`, `cmms`, `fhir`) were **kept** — unambiguous jargon, safe behind word
boundaries, and verified to still match their own text.

43 regression tests added in `tests/test_industry_false_positives.py`, each
pinned to the actual text that broke it. Two of them found dead config in the
audit's own first draft (a negative phrase that could not contain its signal,
and negative contexts naming signals that no longer exist).

---

### Phase 6 — automated discovery and enrichment (2026-09-14)

**The supply gap was a question we never asked.** The scheduler searched
`SEARCH_KEYWORDS[:12]` -- twelve hand-written Data Engineering phrases.
Database/Data Platform and Cloud/Infrastructure had no query terms at all,
which is the entire reason each showed one job in a pool of 882.

Three levers, in order of measured effect:

1. **Description enrichment.** 689 postings had no usable description. Their
   text was never missing from the world, only from our copy: they carried
   real Greenhouse / Lever / Ashby / SmartRecruiters / Workday apply URLs.
   246 descriptions fetched. Visible assessed jobs went 26 -> 67 and
   provisional 253 -> 32.

   The uncomfortable part: 93 posting dates were corrected against the
   employer's own create-time field and **almost all moved older**. A "Junior
   Data Engineer" the GitHub feed dated 2026-08-18 was first published
   2020-02-07. The dashboard had been showing years-old requisitions as
   fresh, so the active pool legitimately shrank.

2. **Employer coverage: 14 -> 34 verified ATS boards.** Every slug probed
   live before being committed, and kept only after confirming the board
   carries the lanes we were short on. Industry reach now includes logistics,
   industrial automation, defense, aerospace, healthcare technology,
   laboratory, utilities and environmental. ATS discovery went from ~190 jobs
   per run to 1,468.

3. **Workday.** 265 postings pointed at it -- the insurers, utilities, health
   systems, manufacturers, universities and food producers whose early-career
   roles never reach a startup ATS (Auto-Owners in Lansing, AEP in Roanoke,
   Tyson in Springdale, Mars in North Sioux City, Polaris in Medina). Its CXS
   detail endpoint carries the full description and a real `startDate`.
   131 enriched; 40 refused by tenant WAFs, recorded as `blocked` rather than
   mistaken for absence.

Family supply, Phase 5 start -> now (visible pool of 84):

| family | before | after Phase 6 | after the work-authorization fix |
|---|---|---|---|
| Software Engineering | 1 | 34 | **27** |
| Analytics / BI | 27 | 20 | 17 |
| Machine Learning | 16 | 18 | 15 |
| Data Engineering | 9 | 13 | 13 |
| AI Engineering | 7 | 11 | 10 |
| Cloud / Infrastructure | 0 | 3 | **2** |
| Database / Data Platform | 0 | 0 | 0 |

The third column is lower on purpose: the postings it removes were in Dublin,
Bengaluru, Toronto and Madrid. See Phase 6.1.

Database/Data Platform is the one gap that did not close, and the reason is
structural rather than a coverage failure -- see Known limitations.

---

### Phase 6.1 -- work authorization is a location question (2026-09-14)

Widening the funnel surfaced a defect the narrow funnel had hidden. The user
is on OPT, so a worksite outside the US is not a harder application -- it is a
different immigration system -- and the location scorer was getting that
wrong in three separate ways.

**1. Remote laundered the country.** The rule read
`if non_us and remote_type != 'remote'`, so any posting whose location said
"remote" skipped the check entirely. `Remote - Spain`, `Remote - Colombia`,
`Remote - Ireland`, `Remote - Estonia` and `Remote in Canada` each scored
**92.0 on location under the printed reason "Remote (US)"**. That is a
fabricated claim about the one attribute the user cannot work around.

**2. The list rejected real US cities.** Non-US detection was 24 bare city and
country names, evaluated before anything else, so `Vancouver, WA` and
`Dublin, OH` were rejected at 5.0 with the card reading "Located outside the
US (vancouver)". `New Mexico` matched `mexico`. `IN-Bengaluru` was a further
trap in the other direction -- India's country code reads as Indiana.

**3. A 5.0 location score never stopped a band.** Location is one weighted
input, so Stripe's bare `Bengaluru` posting sat in APPLY NOW at 78.0. Across
the pool, **45 postings outside the US were in a positive band**, five of them
APPLY NOW.

The fix answers "is this in the US?" in three states rather than two:

* an explicit US marker -- `, XX`, a spelled state, `United States`, `USA`,
  `US` -- settles it, and beats any city name;
* a country or region name is decisive on its own, remote or not;
* a bare foreign city name decides only when nothing says US and the
  canonicalizer resolved no US state;
* and `us_eligible` is **tri-state**. `None` means the posting never said,
  which is not the same as "no" and clamps nothing.

Postings that list both -- Quora's "Remote in USA, Remote in Canada", Epic's
"Canada, United Kingdom, United States" -- are not rejected. They really are
open to US applicants; the other countries become a stated risk instead.

`us_eligible=False` then clamps the positive bands to REVIEW, the same
mechanism the provisional clamp uses. It is a clamp rather than a push down to
SKIP because SKIP is a claim about *fit*, which the location does not support.
Nothing is deleted or hidden: all 903 rows remain, each keeps its numeric
priority score and ordering, and all 74 non-US postings stay reachable
through the filters.

Measured after the fix and a full rescore of all 903 rows:

| | before | after |
|---|---|---|
| non-US postings in a positive band | 45 | **0** |
| postings labelled "Remote (US)" that were not | 14 | **0** |
| US postings wrongly rejected as foreign | 4 | **0** |
| stored rows | 903 | 903 |

The four wrongly rejected were `Vancouver, WA` (Banfield), `Dublin, OH`
(OCLC), `Canada, United Kingdom, United States` (Epic Games) and
`SEA, SF, NY, Toronto` (Stripe) -- the last two being postings that list the
US alongside somewhere else.

37 regression tests in `tests/test_work_authorization_location.py`, every
location string taken verbatim from the stored pool.

---

## 4. Implementation plan

Each phase ships independently, keeps the suite green, and preserves every
`AGENTS.md` invariant. No phase deletes stored job records.

### Phase 2 — Data pipeline correctness *(smallest, highest confidence)*

1. **Ashby date mapping needs no fix** — verified correct against the live
   API. Add a regression test pinning `publishedAt` → `date_posted` and
   `date_posted_origin = 'feed'`, so the mapping cannot silently drift.
2. **Validate ATS board slugs** — add a `scripts/verify_ats_boards.py` and a
   `board_ok` health signal so a 404 slug reports `failed` with the HTTP code
   instead of silently contributing 0. Remove/replace the 5 dead slugs.
3. **Add canonical lifecycle `status`** column (`ACTIVE / CLOSED / STALE /
   NEEDS_VERIFICATION`) derived from existing signals — additive, existing
   columns untouched.
4. **Retention policy** — mark postings past `MAX_JOB_AGE_DAYS` as `STALE`
   and exclude from default views. Records are retained, never deleted.
5. Tests: Ashby date handling, dead-slug health, status derivation, retention.

### Phase 3 — Career engine *(the unlock)*

1. **Rewrite the family taxonomy** to V2's seven families, config-driven in
   `config/careers.py`:
   `SOFTWARE_ENGINEERING, AI_ENGINEERING, MACHINE_LEARNING, DATA_ENGINEERING,
   DATABASE_DATA_PLATFORM, ANALYTICS_BI, CLOUD_INFRASTRUCTURE`
   with the full title lists from §3. Keep the existing family constants as
   aliases so stored rows and tests keep resolving.
2. **Retire `ROLE_AVOID` as a title blocklist.** Replace with a *seniority*
   gate (senior/staff/principal/lead/manager/director/architect) plus a
   relevance score. A `Software Engineer I` must be eligible; a
   `Senior Frontend Engineer` must not.
3. **Extend `_ROLE_ANCHORS`** with software/AI/cloud anchors so overlap
   matching works across all seven families.
4. **Multi-family classification** — add `role_family_secondary`; classify
   from description, not title alone (§4).
5. **Replace the `role_tier.isnot(None)` gate** in `realistic_filters` with a
   family-based gate, and replace `BRIEFING_MAX_ROLE_TIER` with per-family
   user-selectable inclusion so AI/ML is no longer excluded by default.
6. **Expand industries** to the full §6 list with signal phrases.
7. **Add grouped location config** (§7 states/cities) and remove the blanket
   `EXCLUDED_STATES = ['CA','WA','OR']` in favour of user preference.
8. **Candidate profile** → a real editable structure (§2) covering MS CS
   Northeastern, May 2027, F-1/OPT, and the actual skill list.

### Phase 4 — Matching & scoring

1. **Hidden Role Score** (§5, §15) — promote `hidden_fit` boolean to a 0–100
   score with an explicit stated reason.
2. **Discovery Score** (§15) — from measurable signals only: source type
   (ATS-direct vs aggregator), industry under-the-radar flag, market size,
   title obviousness, source count. **No invented applicant/competition
   numbers.**
3. **Recalibrate `MATCH_WEIGHTS`** so a strong early-career fit in any of the
   seven families can actually reach 75+ (`STRONG_MATCH_MIN`).
4. **Five priority bands** (§17) with migration of stored
   `application_recommendation` values.
5. **Work-authorization** — keep the existing green/yellow/red/unknown engine
   (already correct); extend phrase coverage for OPT / STEM OPT (§16).
6. Tests: score calibration per family, hidden-role reasons, discovery score
   determinism, band migration.

### Phase 5 — Dashboard

Restructure Today around §18: summary tiles (New Jobs Today · Strong Matches ·
Hidden Gems · Application Queue) then the six category sections (Direct
Matches · AI/ML · Software Engineering · Data/Database · Cloud/Infra · Hidden
Gems). Job cards gain career family, industry, hidden-role indicator and
work-authorization status. Add the §26 user controls. Keep `freshnessChip` /
`discoveryChip` separation and `renderSourceHealth` reasons intact.

### Phase 6 — Automated discovery

1. `services/discovery.py` — a **career-family × industry × location matrix**
   generator with per-family query variants (§20, §21).
2. Rotation and budgeting so a 3-hourly run covers the matrix over time
   instead of firing hundreds of queries at once.
3. Persist which combination produced each job, so §23 "previously seen" vs
   "newly discovered" stays honest (`first_seen` already guarantees this).
4. **Expand ATS boards toward §6/§7 employers** — every slug verified live
   against the API before it is committed. No slug is added on a guess.

### Phase 7 — Testing

Extend the suite to the §28 checklist: duplicates, stale, closed, missing
dates, invalid URLs, duplicate sources, senior roles, internships, new-grad
roles, hidden roles, work authorization, score calculation — per family.

---

## 5. Decisions taken (2026-09-10)

1. **Workday adapter (§9)** — **deferred** to a later phase. The blocked volume
   is in the seven families and the discovery matrix; Workday's per-tenant
   endpoints are added once the funnel is proven.
2. **Semantic matching (§24)** — **stay deterministic** for now. No LLM or
   embedding dependency. Classification is built behind a single interface
   (`services/careers.py::classify`) so an embedding backend can be added later
   without reworking callers. Keeps the suite hermetic and the system free/fast.
3. **The 686 stale stored jobs** — **marked `STALE` and hidden from default
   views**, records retained and reachable via an explicit filter. Nothing is
   deleted, so `first_seen` history (and therefore honest
   "newly discovered" vs "previously seen") is preserved.

## 6. Invariants this plan must not break

Carried forward from `AGENTS.md`, all still enforced:

1. Freshness from `date_posted` against *now* — never `date_scraped` / `first_seen`.
2. Rediscovery moves `last_seen` only.
3. `date_posted` is the source's date or `NULL`.
4. "New" means `first_seen` within the window.
5. Apply enabled only for `application_url_status == 'verified'`.
6. A source that cannot run reports `disabled` **with a reason**.
7. Nothing fabricated — jobs, companies, URLs, dates, salaries, sponsorship,
   applicant counts. Unknown is stored and shown as unknown.
8. Scraping never writes the profile.
9. Config precedence: env > stored preference > code default.
10. One switch per source.
