"""The Phase 5 dashboard: career families, priority sections, freshness (§1, §2, §8).

Answers "what should I look at today" as a set of *sections* rather than one
flat list, and reports the counts the navigation needs.

Rules
-----
* **Scope defaults to NEW + RECENT active postings** (§8). The whole
  historical pool stays reachable through explicit filters (§9) — it just does
  not lead. `scope.total_active` reports what was left out so the UI can say
  so rather than silently hiding it.
* **Sections reuse `briefing.realistic_filters`**, so the dashboard, Today and
  the Jobs list can never disagree about what is applyable.
* **The canonical five-band mapping is preserved.** Sections read
  `application_recommendation` through `priority.canonical_action`, so a row
  scored by the pre-V2 four-band engine still lands in the right section.
* **Nothing is asserted without data.** Counts come from stored columns;
  provisional postings are counted and labelled as provisional, never folded
  in with assessed ones.
* **Read-only.** This module never writes, and never rescores.
"""

from datetime import datetime, timedelta, timezone

from config import careers
from config.settings import Config
from services import freshness, lifecycle, priority
from services.briefing import applyable_query, realistic_filters
from services.role_family import canonical_family, label_for

#: Section order is the answer to "what do I do next", strongest first (§2).
SECTION_ORDER = ('apply_now', 'high_priority', 'review', 'hidden_gems', 'fresh')

SECTION_META = {
    'apply_now': {
        'title': 'Apply now',
        'icon': 'rocket',
        'detail': 'Assessed, strong fit, and fresh — these are today\'s work.',
        'empty': 'Nothing has cleared the Apply Now bar in this scope.',
    },
    'high_priority': {
        'title': 'High priority',
        'icon': 'circle-check',
        'detail': 'Assessed and a strong fit — worth applying to this week.',
        'empty': 'No high-priority matches in this scope.',
    },
    'review': {
        'title': 'Review',
        'icon': 'eye',
        'detail': ('Worth a look. Postings we could not read in full sit here '
                   'and are marked provisional.'),
        'empty': 'Nothing waiting for review in this scope.',
    },
    'hidden_gems': {
        'title': 'Hidden gems',
        'icon': 'gem',
        'detail': ('Roles an obvious-title search would have missed, whose '
                   'responsibilities still overlap your background.'),
        'empty': 'No hidden roles detected in this scope.',
    },
    'fresh': {
        'title': 'Just posted',
        'icon': 'bolt',
        'detail': 'Posted in the last 48 hours, by posting date.',
        'empty': 'Nothing posted in the last 48 hours.',
    },
}

#: How many jobs each section returns by default.
SECTION_LIMIT = 12

#: Scoring breakdowns no Today card reads. The job detail modal fetches its
#: own copy from /api/jobs/<id>, which keeps every one of them. At 36 cards
#: these were ~220 KB of a ~470 KB response, and responses past ~384 KB were
#: being cut off on this machine's loopback (connection reset after a ~19 s
#: stall, reproduced against a plain http.server too).
CARD_OMITTED_FIELDS = (
    'priority_breakdown', 'hidden_role_breakdown', 'readiness_breakdown',
    'opportunity_breakdown', 'match_breakdown', 'competition_breakdown',
    'skill_gap_matrix',
)


def card_dict(job):
    """One Today card: the list serialization minus the unused breakdowns.

    `eligibility` and `apply_status_detail` stay whole -- the card shows the
    verdict, the matched refusal words and the Apply tooltip. Of the
    discovery breakdown the card reads only `reasons`.
    """
    data = job.to_dict(summary=True)
    for field in CARD_OMITTED_FIELDS:
        data.pop(field, None)
    discovery = data.get('discovery_breakdown')
    if isinstance(discovery, dict):
        data['discovery_breakdown'] = {'reasons': discovery.get('reasons') or []}
    return data

#: "Just posted" window, in hours.
FRESH_HOURS = 48


def _now():
    return datetime.now(timezone.utc)


def _scoped_query(models, freshness_categories=None, families=None,
                  realistic=True, now=None):
    """The applyable pool, narrowed to the requested freshness scope.

    Lifecycle exclusion (CLOSED / STALE) comes from `realistic_filters`, so
    §9 is enforced in exactly one place.
    """
    Job = models['Job']
    now = now or _now()
    query = applyable_query(Job, realistic=realistic)

    categories = set(freshness_categories or freshness.DEFAULT_CATEGORIES)
    if categories and categories != set(freshness.CATEGORIES):
        clauses = []
        ranges = {
            freshness.NEW: (now - timedelta(days=7), None),
            freshness.RECENT: (now - timedelta(days=14), now - timedelta(days=7)),
            freshness.AGING: (now - timedelta(days=30), now - timedelta(days=14)),
            freshness.STALE_CATEGORY: (None, now - timedelta(days=30)),
        }
        for name, (floor, ceiling) in ranges.items():
            if name not in categories:
                continue
            parts = [Job.date_posted.isnot(None)]
            if floor is not None:
                parts.append(Job.date_posted >= floor)
            if ceiling is not None:
                parts.append(Job.date_posted < ceiling)
            clauses.append(_and(*parts))
        if freshness.UNKNOWN_CATEGORY in categories:
            clauses.append(Job.date_posted.is_(None))
        if clauses:
            query = query.filter(_or(*clauses))

    if families:
        from services.role_family import expand_family_values

        values = expand_family_values(families)
        if values:
            query = query.filter(Job.role_family.in_(values))
    return query


def _and(*clauses):
    from sqlalchemy import and_
    return and_(*clauses)


def _or(*clauses):
    from sqlalchemy import or_
    return or_(*clauses)


def _is_provisional(job):
    weight = getattr(job, 'match_measured_weight', None)
    if weight is None:
        return None
    return weight < Config.PRIORITY_CONFIDENCE_MIN_WEIGHT


def family_counts(models, freshness_categories=None, now=None):
    """Per-family counts for the navigation (§1).

    Every one of the seven families is listed even at zero, so the nav does
    not silently shrink when a lane has nothing today.
    """
    Job = models['Job']
    query = _scoped_query(models, freshness_categories, now=now)
    rows = query.with_entities(Job.role_family, Job.date_posted).all()

    tallies = {key: {'count': 0, 'new': 0} for key in careers.families()}
    other = {'count': 0, 'new': 0}
    for family, date_posted in rows:
        resolved = canonical_family(family)
        bucket = tallies.get(resolved, other)
        bucket['count'] += 1
        if freshness.category_from_date(date_posted, now=now) == freshness.NEW:
            bucket['new'] += 1

    out = [
        {
            'key': key,
            'label': careers.label_for(key),
            'short': careers.CAREER_FAMILIES[key].get('short'),
            'fit_priority': careers.fit_priority(key),
            'count': tallies[key]['count'],
            'new_count': tallies[key]['new'],
        }
        for key in careers.families()
    ]
    if other['count']:
        out.append({
            'key': 'OTHER', 'label': 'Other / unclassified', 'short': 'Other',
            'fit_priority': None, 'count': other['count'],
            'new_count': other['new'],
        })
    return out


def freshness_counts(models, now=None):
    """Counts per §11 category across the whole applyable pool.

    Deliberately *not* scoped to the default categories — this is what tells
    the user how much sits outside the default view (§8).
    """
    Job = models['Job']
    query = applyable_query(Job, realistic=True)
    rows = query.with_entities(Job.date_posted).all()
    tallies = {category: 0 for category in freshness.CATEGORIES}
    for (date_posted,) in rows:
        tallies[freshness.category_from_date(date_posted, now=now)] += 1
    return [
        {
            'category': category,
            'label': freshness.CATEGORY_LABELS[category],
            'detail': freshness.CATEGORY_DESCRIPTIONS[category],
            'count': tallies[category],
            'is_default': category in freshness.DEFAULT_CATEGORIES,
        }
        for category in freshness.CATEGORIES
    ]


def lifecycle_counts(models):
    """Counts per lifecycle status over every stored, non-duplicate row.

    Includes the statuses the dashboard hides, because "270 stale postings are
    being kept out of this view" is information the user should have (§9).
    """
    Job = models['Job']
    rows = (Job.query
            .filter(Job.duplicate_of_id.is_(None))
            .with_entities(Job.lifecycle_status)
            .all())
    tallies = {status: 0 for status in lifecycle.STATUSES}
    unknown = 0
    for (status,) in rows:
        if status in tallies:
            tallies[status] += 1
        else:
            unknown += 1
    out = [
        {
            'status': status,
            'label': lifecycle.STATUS_LABELS[status],
            'detail': lifecycle.STATUS_DESCRIPTIONS[status],
            'count': tallies[status],
            'hidden_by_default': status in lifecycle.HIDDEN_BY_DEFAULT,
        }
        for status in lifecycle.STATUSES
    ]
    if unknown:
        out.append({
            'status': 'UNSCORED', 'label': 'Not yet evaluated',
            'detail': 'No lifecycle status stored yet',
            'count': unknown, 'hidden_by_default': False,
        })
    return out


def _section_jobs(models, section, freshness_categories=None, families=None,
                  limit=SECTION_LIMIT, now=None):
    """Rows for one section, best first."""
    Job = models['Job']
    query = _scoped_query(models, freshness_categories, families, now=now)

    if section == 'hidden_gems':
        query = query.filter(Job.hidden_role_score > 0).order_by(
            Job.hidden_role_score.desc().nullslast(),
            Job.application_priority_score.desc().nullslast(),
        )
    elif section == 'fresh':
        cutoff = (now or _now()) - timedelta(hours=FRESH_HOURS)
        query = query.filter(Job.date_posted.isnot(None),
                             Job.date_posted >= cutoff)
        query = query.order_by(Job.date_posted.desc())
    else:
        # Priority sections. Match on the canonical band *and* its pre-V2
        # aliases so a row scored by the four-band engine is not orphaned.
        band = {
            'apply_now': priority.REC_APPLY_NOW,
            'high_priority': priority.REC_HIGH_PRIORITY,
            'review': priority.REC_REVIEW,
        }[section]
        stored = [band] + [legacy for legacy, current
                           in priority.LEGACY_ACTION_ALIASES.items()
                           if current == band]
        query = query.filter(Job.application_recommendation.in_(stored))
        query = query.order_by(
            Job.application_priority_score.desc().nullslast(),
            Job.date_posted.desc().nullslast(),
        )
    return query.limit(limit).all()


def build_dashboard(models, freshness_categories=None, families=None,
                    limit=SECTION_LIMIT, realistic=True, now=None):
    """The full Phase 5 dashboard payload."""
    Job = models['Job']
    now = now or _now()
    categories = list(freshness_categories or freshness.DEFAULT_CATEGORIES)

    scoped = _scoped_query(models, categories, families, realistic, now)
    in_scope = scoped.count()
    all_active = applyable_query(Job, realistic=realistic).count()

    sections = []
    for key in SECTION_ORDER:
        jobs = _section_jobs(models, key, categories, families, limit, now)
        meta = SECTION_META[key]
        sections.append({
            'key': key,
            'title': meta['title'],
            'icon': meta['icon'],
            'detail': meta['detail'],
            'empty_message': meta['empty'],
            'count': len(jobs),
            'jobs': [card_dict(job) for job in jobs],
        })

    provisional = sum(
        1 for job in scoped.with_entities(Job.match_measured_weight).all()
        if job[0] is not None
        and job[0] < Config.PRIORITY_CONFIDENCE_MIN_WEIGHT
    )
    assessed = sum(
        1 for job in scoped.with_entities(Job.match_measured_weight).all()
        if job[0] is not None
        and job[0] >= Config.PRIORITY_CONFIDENCE_MIN_WEIGHT
    )

    day_ago = now - timedelta(hours=24)
    counts_by_section = {s['key']: s['count'] for s in sections}

    return {
        'generated_at': now.isoformat(),
        'scope': {
            'freshness_categories': categories,
            'families': list(families) if families else None,
            'total_in_scope': in_scope,
            'total_active': all_active,
            'excluded_by_scope': max(0, all_active - in_scope),
            'note': (
                'Leading with {} postings. {} more active postings sit outside '
                'this freshness scope and stay available through the filters.'
            ).format(in_scope, max(0, all_active - in_scope))
            if all_active > in_scope else
            'Showing every active posting in the pool.',
        },
        'summary': {
            'in_scope': in_scope,
            'new_since_yesterday': scoped.filter(
                Job.first_seen.isnot(None), Job.first_seen >= day_ago).count(),
            'apply_now': counts_by_section.get('apply_now', 0),
            'high_priority': counts_by_section.get('high_priority', 0),
            'review': counts_by_section.get('review', 0),
            'hidden_gems': counts_by_section.get('hidden_gems', 0),
            'just_posted': counts_by_section.get('fresh', 0),
            'assessed': assessed,
            'provisional': provisional,
            'application_queue': applyable_query(Job, realistic=False).filter(
                Job.application_status.in_(['applying', 'applied'])).count(),
        },
        'families': family_counts(models, categories, now=now),
        'freshness': freshness_counts(models, now=now),
        'lifecycle': lifecycle_counts(models),
        'sections': sections,
        'bands': [
            {'action': action,
             'label': priority.recommendation_for(
                 _band_probe(action))['label']}
            for action in priority.ACTIONS
        ],
        'thresholds': {
            'apply_now': Config.PRIORITY_BAND_APPLY_NOW,
            'high_priority': Config.PRIORITY_BAND_HIGH,
            'review': Config.PRIORITY_BAND_REVIEW,
            'low_priority': Config.PRIORITY_BAND_LOW,
            'confidence_min_weight': Config.PRIORITY_CONFIDENCE_MIN_WEIGHT,
            'fresh_hours': FRESH_HOURS,
        },
    }


def _band_probe(action):
    """A score that lands in ``action``, for reading its label back."""
    return {
        priority.REC_APPLY_NOW: Config.PRIORITY_BAND_APPLY_NOW,
        priority.REC_HIGH_PRIORITY: Config.PRIORITY_BAND_HIGH,
        priority.REC_REVIEW: Config.PRIORITY_BAND_REVIEW,
        priority.REC_LOW_PRIORITY: Config.PRIORITY_BAND_LOW,
        priority.REC_SKIP: 0,
    }[action]
