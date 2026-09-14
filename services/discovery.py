"""The discovery matrix: career family x industry x location (Phase 6).

Why this exists
---------------
The scheduler used to search ``Config.SEARCH_KEYWORDS[:12]`` — twelve
hand-written Data Engineering phrases — against a flat location list. Two of
the seven career families had **no query terms at all**, which is why
Database / Data Platform and Cloud / Infrastructure each showed one job in the
whole pool. That was never evidence those jobs do not exist; it is evidence we
never asked for them.

This module turns the taxonomy into a systematic search plan:

    career family  x  industry  x  location

7 families x 44 industries x 127 locations is ~39,000 combinations, far more
than any single run should attempt. So the matrix is **rotated**: each run
takes a budgeted slice, and a stored cursor advances so successive runs cover
different ground. Over a day of 3-hourly runs the plan sweeps the whole
family set many times and works steadily through industries and markets.

Design rules
------------
* **Every family gets covered every run.** Rotation happens *within* a family,
  never across families — otherwise the family that happens to sit at the end
  of the cursor starves, which is the bug this module exists to fix.
* **Industry is a filter, not a query parameter.** No job board accepts
  "medical devices" as a search field; industry is something we classify after
  the fact. So industry shapes *employer* selection (which ATS boards we poll)
  rather than the keyword string, and the matrix records it for coverage
  reporting.
* **Nothing is fabricated.** The plan only ever produces search terms and
  location strings. It never invents a company, a URL or a posting.
* **Deterministic.** The same cursor and budget produce the same plan, so a
  run is reproducible and testable.
"""

import json
import logging
from datetime import datetime, timezone

from config import careers, industries, locations
from config.settings import Config

logger = logging.getLogger(__name__)

#: Where the rotation cursor lives. A `Preference` row rather than a new
#: table: it is a single integer, and the preference store already has the
#: env-over-stored precedence rules the rest of the app follows.
CURSOR_KEY = 'discovery_cursor'

#: How many (term, location) pairs one scheduled run should attempt. Kept
#: small because most enabled sources ignore the keyword and return a whole
#: feed; the pairs matter for the sources that do accept a query.
DEFAULT_QUERY_BUDGET = int(getattr(Config, 'DISCOVERY_QUERY_BUDGET', 0) or 24)

#: Locations every run includes, because they are where most remote-friendly
#: postings resolve to. The rotated small markets are added on top.
ANCHOR_LOCATIONS = ('United States', 'Remote')


def families():
    """Career families the user has enabled."""
    return list(getattr(Config, 'ENABLED_CAREER_FAMILIES', careers.families()))


def build_matrix(selected_families=None, selected_industries=None,
                 selected_locations=None):
    """Every ``(family, industry, location)`` combination, as plain dicts.

    Returned whole for reporting and tests. Scheduled runs use
    :func:`query_plan`, which takes a budgeted slice instead.
    """
    # `is None` rather than a falsy check: an explicit empty selection means
    # "nothing selected", not "fall back to everything". Deselecting every
    # family in the UI must not silently search all of them.
    fams = families() if selected_families is None else list(selected_families)
    inds = industries.keys() if selected_industries is None else list(selected_industries)
    locs = (locations.search_locations() if selected_locations is None
            else list(selected_locations))
    matrix = []
    for family in fams:
        for industry in inds:
            for location in locs:
                matrix.append({
                    'family': family,
                    'industry': industry,
                    'location': location,
                })
    return matrix


def matrix_size(selected_families=None, selected_industries=None,
                selected_locations=None):
    """Combination count without materializing the list."""
    fams = len(families() if selected_families is None else selected_families)
    inds = len(industries.keys() if selected_industries is None
               else selected_industries)
    locs = len(locations.search_locations() if selected_locations is None
               else selected_locations)
    return fams * inds * locs


def search_terms(selected_families=None):
    """De-duplicated query variants across the selected families (§21).

    Order is family-major so a truncated list still covers every family
    rather than exhausting the first one.
    """
    return careers.all_query_variants(
        families() if selected_families is None else selected_families)


def rotating_locations(cursor, count):
    """``count`` markets starting at ``cursor``, wrapping around.

    The anchors are always present; the remainder rotate so a 3-hourly
    schedule works through the small markets instead of re-searching Boston
    forever.
    """
    pool = [loc for loc in locations.search_locations()
            if loc not in ANCHOR_LOCATIONS]
    picked = list(ANCHOR_LOCATIONS)
    if not pool or count <= len(picked):
        return picked[:max(count, len(ANCHOR_LOCATIONS))]
    wanted = count - len(picked)
    start = cursor % len(pool)
    for offset in range(wanted):
        picked.append(pool[(start + offset) % len(pool)])
    return picked


def query_plan(cursor=0, budget=None, selected_families=None):
    """The search plan for one run.

    Terms are chosen **one family at a time**, rotating within each family's
    own variant list. That is what guarantees no lane starves: taking the next
    N terms from a single flat list covered only four of seven families per
    run, and whichever family sat past the cursor waited. Database and Cloud
    starving is the exact failure this module was built to end.

    Returns ``{cursor, next_cursor, terms, locations, pairs, families,
    coverage, budget}``. ``pairs`` is the concrete ``(term, location)`` list a
    keyword-capable source iterates.
    """
    budget = budget or DEFAULT_QUERY_BUDGET
    fams = [f for f in (families() if selected_families is None
                        else selected_families)
            if f in careers.CAREER_FAMILIES]
    if not fams:
        return {'cursor': cursor, 'next_cursor': cursor, 'terms': [],
                'locations': [], 'pairs': [], 'families': [], 'coverage': {},
                'budget': budget}

    # Locations first: they bound how many terms fit in the budget.
    location_slots = max(2, min(6, budget // 6))
    chosen_locations = rotating_locations(cursor, location_slots)

    # At least one term per family, so every lane is searched every run.
    per_family = max(1, budget // (len(fams) * max(1, len(chosen_locations))))

    chosen_terms, seen, coverage = [], set(), {}
    for family in fams:
        variants = careers.CAREER_FAMILIES[family]['query_variants']
        if not variants:
            continue
        start = cursor % len(variants)
        taken = 0
        for offset in range(len(variants)):
            if taken >= per_family:
                break
            term = variants[(start + offset) % len(variants)]
            if term in seen:
                continue
            seen.add(term)
            chosen_terms.append(term)
            coverage[family] = coverage.get(family, 0) + 1
            taken += 1

    pairs = [(term, location)
             for term in chosen_terms
             for location in chosen_locations]

    return {
        'cursor': cursor,
        # Advance by the per-family stride so the next run picks up the next
        # variant *within* each family rather than skipping whole families.
        'next_cursor': cursor + per_family,
        'terms': chosen_terms,
        'locations': chosen_locations,
        'pairs': pairs,
        'families': fams,
        'coverage': coverage,
        'budget': budget,
    }


# ---------------------------------------------------------------------------
# Cursor persistence
# ---------------------------------------------------------------------------
def load_cursor(Preference):
    """Current rotation position, or 0."""
    try:
        row = Preference.query.filter_by(key=CURSOR_KEY).first()
    except Exception:
        return 0
    if row is None:
        return 0
    value = row.parsed
    if isinstance(value, dict):
        value = value.get('cursor')
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def save_cursor(db_session, Preference, cursor):
    """Advance the rotation. Best-effort: never breaks a scrape."""
    try:
        row = Preference.query.filter_by(key=CURSOR_KEY).first()
        payload = json.dumps({
            'cursor': int(cursor),
            'updated_at': datetime.now(timezone.utc).isoformat(),
        })
        if row is None:
            row = Preference(key=CURSOR_KEY, value=payload)
            db_session.add(row)
        else:
            row.value = payload
        db_session.commit()
        return True
    except Exception:
        logger.debug('Could not persist the discovery cursor', exc_info=True)
        try:
            db_session.rollback()
        except Exception:
            pass
        return False


def next_plan(db_session, Preference, budget=None, selected_families=None,
              advance=True):
    """Load the cursor, build the plan, and optionally advance it."""
    cursor = load_cursor(Preference)
    plan = query_plan(cursor=cursor, budget=budget,
                      selected_families=selected_families)
    if advance and plan['terms']:
        save_cursor(db_session, Preference, plan['next_cursor'])
    return plan


def coverage_report(selected_families=None):
    """What the matrix spans, for the Insights page and for sanity checks."""
    fams = families() if selected_families is None else list(selected_families)
    return {
        'families': len(fams),
        'industries': len(industries.keys()),
        'locations': len(locations.search_locations()),
        'combinations': matrix_size(fams),
        'search_terms': len(search_terms(fams)),
        'terms_by_family': {
            family: len(careers.CAREER_FAMILIES[family]['query_variants'])
            for family in fams if family in careers.CAREER_FAMILIES
        },
        'query_budget': DEFAULT_QUERY_BUDGET,
    }
