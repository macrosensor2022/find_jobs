"""Canonical job lifecycle status (V2 §10).

Before this module, "is this job still worth showing?" was spread across three
independent columns — ``verification_status``, ``application_url_status`` and
``is_expired`` — and every read path recombined them slightly differently.
This is the single definition.

    ACTIVE              posting is within the age policy and its apply URL
                        was fetched and read
    CLOSED              we have positive evidence the posting is gone (a
                        checked apply URL that came back dead, or the
                        employer's own closing date has passed)
    STALE               older than ``MAX_JOB_AGE_DAYS`` against the source
                        posting date
    NEEDS_VERIFICATION  no positive evidence either way — unchecked, blocked,
                        redirected, or a check that has gone stale

Rules this module holds to, matching the invariants in AGENTS.md:

* Age is measured from ``date_posted`` against *now*. Never from
  ``date_scraped``, ``first_seen`` or ``last_seen``.
* An unknown posting date is never treated as old. It cannot be STALE.
* Nothing is invented. A posting we have not checked is
  ``NEEDS_VERIFICATION`` — never optimistically ACTIVE.
"""

from config.settings import Config
from services.freshness import age_hours, needs_reverification
from services.verification import DEAD, VERIFIED

ACTIVE = 'ACTIVE'
CLOSED = 'CLOSED'
STALE = 'STALE'
NEEDS_VERIFICATION = 'NEEDS_VERIFICATION'

STATUSES = (ACTIVE, CLOSED, STALE, NEEDS_VERIFICATION)

#: Statuses hidden from the default dashboard. Records are retained and stay
#: reachable through an explicit filter — nothing is deleted.
HIDDEN_BY_DEFAULT = (CLOSED, STALE)

STATUS_LABELS = {
    ACTIVE: 'Active',
    CLOSED: 'Closed',
    STALE: 'Stale',
    NEEDS_VERIFICATION: 'Needs verification',
}

STATUS_DESCRIPTIONS = {
    ACTIVE: 'Within the age policy, apply link checked and reachable',
    CLOSED: "The apply link came back dead, or the employer's closing date passed",
    STALE: 'Older than the maximum job age policy',
    NEEDS_VERIFICATION: 'Not yet confirmed — the apply link needs a check',
}


def closing_passed(closing_date, now=None):
    """The closing date as ``YYYY-MM-DD`` once it has fully passed, else None.

    Unknown is not closed: a NULL deadline means the employer set none or we
    never read one.
    """
    if not closing_date:
        return None
    from datetime import datetime, timedelta, timezone
    if isinstance(closing_date, str):
        try:
            closing_date = datetime.fromisoformat(closing_date.replace('Z', '+00:00'))
        except ValueError:
            return None
    if closing_date.tzinfo is None:
        closing_date = closing_date.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    if now >= closing_date + timedelta(days=1):
        return closing_date.date().isoformat()
    return None


def _get(job, key, default=None):
    if isinstance(job, dict):
        return job.get(key, default)
    return getattr(job, key, default)


def evaluate(job, now=None, max_age_days=None):
    """Resolve a job's lifecycle status. Returns ``{status, label, reason}``.

    Precedence is deliberate:

    1. ``CLOSED`` — a dead apply URL is the strongest evidence we have, and it
       outranks age. A 3-day-old posting whose link is dead is closed, not new.
    2. ``STALE`` — past the age policy. Checked before verification so we do
       not spend verification budget on postings we would not show anyway.
    3. ``NEEDS_VERIFICATION`` — no positive evidence, or the last check aged out.
    4. ``ACTIVE`` — everything else.
    """
    max_age_days = max_age_days or Config.MAX_JOB_AGE_DAYS

    url_status = _get(job, 'application_url_status') or 'unknown'
    if url_status == DEAD:
        return {
            'status': CLOSED,
            'label': STATUS_LABELS[CLOSED],
            'reason': 'The apply link was checked and reported dead',
        }

    # The employer's own application deadline is positive evidence too. A
    # date-only deadline ("2026-11-04") is open through that whole day.
    closing = closing_passed(_get(job, 'closing_date'), now=now)
    if closing:
        return {
            'status': CLOSED,
            'label': STATUS_LABELS[CLOSED],
            'reason': f"The employer's closing date ({closing}) has passed",
        }

    hours = age_hours(_get(job, 'date_posted'), now=now)
    if hours is not None and hours > max_age_days * 24:
        return {
            'status': STALE,
            'label': STATUS_LABELS[STALE],
            'reason': (
                f'Posted {hours // 24} days ago, past the '
                f'{max_age_days}-day age policy'
            ),
        }

    if url_status != VERIFIED:
        # 'unknown' and 'unverified' mean nobody has looked; 'blocked' and
        # 'redirected' mean the look was inconclusive. None of them is
        # evidence the job is live, so none of them may read as ACTIVE.
        return {
            'status': NEEDS_VERIFICATION,
            'label': STATUS_LABELS[NEEDS_VERIFICATION],
            'reason': f'Apply link status is "{url_status}"',
        }

    if needs_reverification(_get(job, 'last_verified_at'), now=now):
        return {
            'status': NEEDS_VERIFICATION,
            'label': STATUS_LABELS[NEEDS_VERIFICATION],
            'reason': (
                f'Last verified more than '
                f'{Config.VERIFY_STALE_AFTER_HOURS}h ago'
            ),
        }

    return {
        'status': ACTIVE,
        'label': STATUS_LABELS[ACTIVE],
        'reason': 'Apply link verified and within the age policy',
    }


def status_for(job, now=None, max_age_days=None):
    """Just the status string."""
    return evaluate(job, now=now, max_age_days=max_age_days)['status']


def is_hidden_by_default(status):
    return status in HIDDEN_BY_DEFAULT


def refresh_lifecycle(db_session, Job, now=None, max_age_days=None):
    """Recompute the stored ``lifecycle_status`` column for every job.

    Like ``freshness_bucket``, the column exists so the pipeline can filter in
    SQL and goes stale as wall-clock time passes — a job stored as ACTIVE
    yesterday may be STALE today. Read paths use ``Job.live_lifecycle_status()``;
    this rebuilds the column at startup, after every scrape, and from
    ``rescore_all.py``.

    Returns a ``{status: count}`` summary of what was written.
    """
    counts = {status: 0 for status in STATUSES}
    changed = 0
    for job in Job.query.all():
        status = status_for(job, now=now, max_age_days=max_age_days)
        counts[status] += 1
        if job.lifecycle_status != status:
            job.lifecycle_status = status
            changed += 1
    if changed:
        db_session.commit()
    counts['changed'] = changed
    return counts
