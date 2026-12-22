"""Refresh observability — "did the site actually update, and when next?".

This module adds no new store of truth. Everything it reports is read back
from rows the discovery pipeline already writes:

    SearchRun   one row per discovery run (trigger, status, counters, timings)
    SourceRun   one row per source inside a run (status, discovered, accepted)
    Job         the pool itself, for freshness and lifecycle counts

The only things it persists are the two facts nothing else records: when the
user last looked at the feed (for "new since last visit") and nothing else.
Both live in the existing ``preference`` table, so there is no migration and
no second copy of the run history to drift out of sync.

Why a run can be reported as ``interrupted``
--------------------------------------------
``SearchRun.status`` is set to ``running`` when a run opens and rewritten when
it finishes. A process killed mid-run — closing the terminal, a machine
restart — leaves the row saying ``running`` forever. Rather than silently
treat that as "still going", a run whose start is older than
``RUN_STALL_HOURS`` and which no live scrape claims is reported as
``interrupted``: an honest "this one never reported back".
"""

import json
from datetime import datetime, timedelta, timezone

from config.settings import Config
from services import freshness, lifecycle, source_health

#: A `running` SearchRun older than this, with no scrape in flight, never
#: finished. Comfortably longer than a real run (minutes) so a slow but live
#: run is never mislabelled.
RUN_STALL_HOURS = 6

LAST_VISIT_KEY = 'feed_last_visit'


def _utcnow():
    return datetime.now(timezone.utc)


def _as_utc(value):
    if value is None:
        return None
    if getattr(value, 'tzinfo', None) is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(value):
    value = _as_utc(value)
    return value.isoformat() if value else None


def _humanize(seconds):
    """`8460` -> `'2h 21m'`. Negative input is clamped to zero."""
    seconds = max(0, int(seconds or 0))
    days, rem = divmod(seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes = rem // 60
    if days:
        return f'{days}d {hours}h'
    if hours:
        return f'{hours}h {minutes}m'
    if minutes:
        return f'{minutes}m'
    return 'less than a minute'


# ---------------------------------------------------------------------------
# Last visit ("new since …")
# ---------------------------------------------------------------------------

def get_last_visit(db_session, Preference):
    """When the user last marked the feed as seen, or None."""
    try:
        row = Preference.query.filter_by(key=LAST_VISIT_KEY).first()
    except Exception:
        return None
    if row is None:
        return None
    value = row.parsed if isinstance(row.parsed, dict) else None
    raw = (value or {}).get('at') if value else row.value
    if not raw:
        return None
    try:
        return _as_utc(datetime.fromisoformat(str(raw)))
    except (TypeError, ValueError):
        return None


def set_last_visit(db_session, Preference, when=None):
    """Record that the user has seen the feed up to `when` (default: now)."""
    when = _as_utc(when) or _utcnow()
    row = Preference.query.filter_by(key=LAST_VISIT_KEY).first()
    payload = json.dumps({'at': when.isoformat()})
    if row is None:
        row = Preference(key=LAST_VISIT_KEY, value=payload)
        db_session.add(row)
    else:
        row.value = payload
    db_session.commit()
    return when


def new_since(Job, since, realistic=True):
    """Jobs whose *first* discovery is after `since`.

    Keyed on ``first_seen`` — which never moves once set — so a job that was
    merely rediscovered by a later run can never be counted as new. Falls back
    to ``date_scraped`` for rows stored before ``first_seen`` existed; that
    column has the same write-once contract.
    """
    if since is None:
        return []
    since = _as_utc(since)
    query = Job.query.filter(
        (Job.first_seen.isnot(None) & (Job.first_seen >= since))
        | (Job.first_seen.is_(None) & (Job.date_scraped >= since))
    )
    if realistic:
        from services.briefing import realistic_filters

        for condition in realistic_filters(Job):
            query = query.filter(condition)
    return query.order_by(Job.first_seen.desc().nullslast()).all()


# ---------------------------------------------------------------------------
# Run history
# ---------------------------------------------------------------------------

def run_status(run, now=None):
    """The status to report for a stored run — see module docstring."""
    from backend import scrape_state

    status = (run.status or '').lower()
    if status != 'running':
        return status
    started = _as_utc(run.started_at)
    now = now or _utcnow()
    if started and (now - started) > timedelta(hours=RUN_STALL_HOURS):
        return 'interrupted'
    if not scrape_state.is_running():
        return 'interrupted'
    return 'running'


def summarize_run(run, SourceRun=None, now=None):
    """One run as the dashboard needs it: counts, timing, per-source outcome."""
    if run is None:
        return None
    now = now or _utcnow()
    status = run_status(run, now=now)
    completed = _as_utc(run.completed_at)
    started = _as_utc(run.started_at)
    reference = completed or started

    sources = []
    if SourceRun is not None:
        rows = (
            SourceRun.query.filter_by(search_run_id=run.id)
            .order_by(SourceRun.started_at.asc())
            .all()
        )
        sources = [
            {
                'source': row.source,
                'label': source_health.source_label(row.source),
                'status': row.status,
                'discovered': row.jobs_discovered or 0,
                'new': row.jobs_accepted or 0,
                'matched': row.jobs_matched or 0,
                'duplicates': row.duplicates or 0,
                'rejected': row.jobs_rejected or 0,
                'message': row.message,
                'error': row.error_message,
                'duration_seconds': row.duration_seconds,
            }
            for row in rows
        ]

    attempted = [s for s in sources if s['status'] != source_health.STATUS_DISABLED]
    successful = [s for s in sources if s['status'] == source_health.STATUS_SUCCESS]
    empty = [s for s in sources if s['status'] == source_health.STATUS_EMPTY]
    failed = [s for s in sources if s['status'] == source_health.STATUS_FAILED]
    disabled = [s for s in sources if s['status'] == source_health.STATUS_DISABLED]

    return {
        'id': run.id,
        'trigger': run.trigger,
        'status': status,
        'started_at': _iso(started),
        'completed_at': _iso(completed),
        'age_seconds': int((now - reference).total_seconds()) if reference else None,
        'age_text': _humanize((now - reference).total_seconds()) if reference else None,
        'duration_seconds': (
            round((completed - started).total_seconds(), 1)
            if (completed and started) else None
        ),
        'sources_attempted': len(attempted),
        'sources_successful': len(successful),
        'sources_empty': len(empty),
        'sources_failed': len(failed),
        'sources_disabled': len(disabled),
        'new_jobs': run.jobs_accepted or 0,
        'existing_refreshed': run.duplicates or 0,
        'duplicates': run.duplicates or 0,
        'discovered': run.jobs_discovered or 0,
        'matched': run.jobs_matched or 0,
        'rejected': run.jobs_rejected or 0,
        'too_old': run.jobs_stale or 0,
        'error_count': run.error_count or 0,
        'error_summary': run.error_summary,
        # Speed and coverage side by side, so a faster first result can never
        # hide that the run read less.
        'first_result_seconds': getattr(run, 'first_result_seconds', None),
        'first_verified_seconds': getattr(run, 'first_verified_seconds', None),
        'first_shortlist_seconds': getattr(run, 'first_shortlist_seconds', None),
        'coverage': _coverage(run),
        'sources': sources,
    }


def _coverage(run):
    import json
    try:
        return json.loads(getattr(run, 'coverage_json', None) or 'null')
    except (TypeError, ValueError):
        return None


def last_runs(SearchRun, limit=10):
    return SearchRun.query.order_by(SearchRun.started_at.desc()).limit(limit).all()


def last_successful_run(SearchRun):
    return (
        SearchRun.query.filter(SearchRun.status == 'completed')
        .order_by(SearchRun.completed_at.desc().nullslast(),
                  SearchRun.started_at.desc())
        .first()
    )


def last_failed_run(SearchRun, now=None):
    """The most recent run that failed or never reported back."""
    now = now or _utcnow()
    for run in last_runs(SearchRun, limit=25):
        if run_status(run, now=now) in ('failed', 'interrupted'):
            return run
    return None


def pool_snapshot(Job, now=None):
    """Current-state counts: freshness categories and lifecycle statuses.

    Deliberately computed from ``date_posted`` and the lifecycle column now,
    not from whatever a run wrote hours ago — the whole point is to describe
    the database as it stands after the refresh.
    """
    now = now or _utcnow()
    counts = {name: 0 for name in freshness.CATEGORIES}
    life = {name: 0 for name in lifecycle.STATUSES}
    total = 0
    visible = 0
    for posted, status, hidden in Job.query.with_entities(
        Job.date_posted, Job.lifecycle_status, Job.is_hidden,
    ).all():
        total += 1
        if not hidden:
            visible += 1
        counts[freshness.category_from_date(posted, now=now)] += 1
        if status in life:
            life[status] += 1
    return {
        # `total` is every row we have ever stored, because §17 says nothing is
        # deleted — that number only goes up. `visible` excludes rows the user
        # hid, and is the figure `/api/stats.total_jobs` reports. Naming both
        # keeps the two endpoints from *looking* like they disagree when they
        # are answering different questions.
        'total': total,
        'visible': visible,
        'freshness': counts,
        'lifecycle': life,
        'hidden_by_default': sum(
            life[name] for name in lifecycle.HIDDEN_BY_DEFAULT
        ),
    }


def schedule_snapshot():
    """Interval, next fire time and backend, straight from the scheduler."""
    from backend import scheduler as scheduler_module

    status = scheduler_module.status()
    next_at = _as_utc(
        datetime.fromisoformat(status['next_run_at'])
    ) if status.get('next_run_at') else None
    now = _utcnow()
    return {
        'enabled': bool(status.get('running')),
        'backend': status.get('backend'),
        'interval_hours': status.get('interval_hours'),
        'mode': status.get('mode'),
        'next_run_at': _iso(next_at),
        'next_run_in_seconds': (
            int((next_at - now).total_seconds()) if next_at else None
        ),
        'next_run_in_text': (
            _humanize((next_at - now).total_seconds()) if next_at else None
        ),
        'requires_app_running': status.get('requires_app_running', True),
    }


def build_status(models, db_session=None, now=None):
    """The full refresh report behind ``/api/refresh/status``.

    `models` is a dict of model classes so this module stays importable without
    Flask: ``{'Job': Job, 'SearchRun': SearchRun, 'SourceRun': SourceRun,
    'Preference': Preference}``.
    """
    from backend import scrape_state

    Job = models['Job']
    SearchRun = models['SearchRun']
    SourceRun = models.get('SourceRun')
    Preference = models.get('Preference')

    now = now or _utcnow()
    snapshot = scrape_state.snapshot()
    running = snapshot['status'] == 'running'

    latest = SearchRun.query.order_by(SearchRun.started_at.desc()).first()
    successful = last_successful_run(SearchRun)
    failed = last_failed_run(SearchRun, now=now)

    last_visit = (
        get_last_visit(db_session, Preference) if Preference is not None else None
    )
    # With no recorded visit, the useful default is "what the last refresh
    # brought in", so the window opens when that run *started*. Using its
    # completion instead would always report zero — the run finishes after it
    # stores everything it found.
    since = last_visit or (_as_utc(successful.started_at) if successful else None)
    new_rows = new_since(Job, since) if since else []

    return {
        'generated_at': _iso(now),
        'in_progress': running,
        'current': {
            'trigger': snapshot.get('trigger'),
            'started_at': snapshot.get('started_at'),
            'message': snapshot.get('message'),
            'progress': snapshot.get('progress') or {},
        } if running else None,
        'last_run': summarize_run(latest, SourceRun, now=now),
        'last_successful_run': summarize_run(successful, SourceRun, now=now),
        'last_failed_run': summarize_run(failed, SourceRun, now=now),
        'schedule': schedule_snapshot(),
        'pool': pool_snapshot(Job, now=now),
        'new_since': {
            'since': _iso(since),
            'basis': 'last_visit' if last_visit else 'last_successful_refresh',
            'count': len(new_rows),
            'job_ids': [job.id for job in new_rows[:50]],
        },
        'sources': source_health.configured_sources(),
    }
