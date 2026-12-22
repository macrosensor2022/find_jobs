"""Material changes to a stored posting, and the alerts they raise.

A requisition the employer edits is still the same job (employer +
requisition id is the identity, ``services/dedupe``). What changed is kept as
a short history: the title, the cohort it names, its graduation and start
windows, its location / work arrangement and its authorization wording.

What is *not* a material change: a new posting date, a new tracking URL, or
the job simply being seen again (AGENTS.md #2). Those move ``date_posted`` /
``last_seen`` and never create a change row or make the job a new find.

A change on a job the user applied to is an alert (shown on Today until
acknowledged) and is noted in the application's own history. The
application's status, notes and earlier events are never modified.
"""

import json
import logging
import re
from datetime import datetime, timezone

from config.settings import Config
from services import posting_facts as pf

logger = logging.getLogger(__name__)

#: Matches that are an identifier, not a fuzzy guess. Only these may rename a
#: stored job: a fuzzy match already required the titles to agree.
STRONG_MATCHES = ('external_id', 'requisition', 'url', 'ats_requisition')

FIELD_LABELS = {
    'title': 'Title',
    'cohort': 'Cohort',
    'graduation_window': 'Graduation window',
    'start_window': 'Start date',
    'location': 'Location',
    'work_arrangement': 'Work arrangement',
    'authorization': 'Work-authorization wording',
}

_FACT_FIELDS = ('cohort', 'graduation_window', 'start_window', 'work_arrangement',
                'authorization')


def _norm(text):
    return re.sub(r'\s+', ' ', (text or '').strip()).lower()


#: Workday's list view summarises several worksites as "3 Locations".
_LOCATION_SUMMARY = re.compile(r'^\s*\d+\s+locations?\s*$', re.I)


#: A work-arrangement label some boards append to the worksite. Whether the
#: arrangement changed is the ``work_arrangement`` fact's call, not the city's.
_ARRANGEMENT_LABEL = re.compile(r'\(\s*(hybrid|remote|on-?site|in[- ]office)\s*\)', re.I)


def _place_parts(location):
    location = _ARRANGEMENT_LABEL.sub(' ', location or '')
    return [p for p in re.split(r'[;|/]|\s+or\s+', location) if p.strip()]


def _places(location):
    """The set of cities a location string names ("Duncan, SC" and "Duncan,
    South Carolina, United States" are one place)."""
    return {re.sub(r'[^a-z ]', '', p.split(',')[0].lower()).strip()
            for p in _place_parts(location)} - {''}


def _words(location):
    return set(re.findall(r'[a-z]+', _ARRANGEMENT_LABEL.sub(' ', location or '').lower()))


#: A two-letter state as "City, ST" or Workday's "ST - City".
_STATE_CODE = re.compile(r',\s*([A-Z]{2})\b|^\s*([A-Z]{2})\s+-\s')


def _state(location):
    match = _STATE_CODE.search(location or '')
    return (match.group(1) or match.group(2)) if match else None


def location_changed(old, new):
    """A material location change: not a reformatting, not a summary.

    Live 2026-11-30: Workday dropping "(Hybrid)" from "CO - Centennial
    (Hybrid)", and "Atlanta, GA" coming back as "STORE SUPPORT CENTER,
    ATLANTA - 9090", were recorded as moves. One worksite on each side whose
    city appears in the other is the same place; a different city, or a site
    added or removed, is still a change."""
    if not old or not new or _LOCATION_SUMMARY.match(new) or _LOCATION_SUMMARY.match(old):
        return False
    if _norm(old) == _norm(new):
        return False
    single = len(_place_parts(old)) == 1 and len(_place_parts(new)) == 1
    if single and len({_state(old), _state(new)} - {None}) == 2:
        return True                     # Columbus, OH -> Columbus, GA
    old_places, new_places = _places(old), _places(new)
    if old_places == new_places:
        return False
    if single:
        for places, other in ((old_places, new), (new_places, old)):
            words = _words(other)
            if places and all(set(p.split()) <= words for p in places):
                return False
    return True


def _display(facts, field):
    """A readable value for a fact field, for the history row."""
    facts = facts or {}
    if field == 'cohort':
        return (facts.get('cohort') or {}).get('label')
    if field in ('graduation_window', 'start_window'):
        windows = (facts.get(field) or {}).get('windows') or []
        return ', '.join(w['text'] for w in windows) or None
    if field == 'work_arrangement':
        data = facts.get('work_arrangement') or {}
        parts = [data.get('type') or '']
        if data.get('allowed_states'):
            parts.append('only ' + ', '.join(data['allowed_states']))
        if data.get('excluded_states'):
            parts.append('not ' + ', '.join(data['excluded_states']))
        return '; '.join(p for p in parts if p) or None
    if field == 'authorization':
        excerpts = (facts.get('authorization') or {}).get('excerpts') or []
        return ' / '.join(excerpts) or None
    return None


def _evidence(facts, field):
    facts = facts or {}
    if field == 'authorization':
        return ' / '.join((facts.get('authorization') or {}).get('excerpts') or []) or None
    return (facts.get(field) or {}).get('evidence')


def detect(existing, job_data, existing_facts=None):
    """``(changes, incoming_facts, full_text)`` for an incoming listing of a
    stored job.

    ``full_text`` says the incoming description is complete enough to stand
    for the posting (not a preview, not much shorter than what we hold); a
    fact the incoming text no longer states only counts as changed then —
    absence in a truncated copy is not evidence it was removed.
    """
    title = (job_data.get('title') or '').strip()
    description = job_data.get('description') or ''
    old_facts = existing_facts if existing_facts is not None else pf.load(existing)
    new_facts = pf.extract(title or existing.title, description or existing.description,
                           job_data.get('location') or existing.location,
                           getattr(existing, 'remote_type', None))
    held = len(existing.description or '')
    full_text = (bool(description) and not job_data.get('description_partial')
                 and len(description) >= Config.MIN_DESCRIPTION_CHARS
                 and len(description) >= 0.8 * held)

    changes = []
    if title and _norm(title) != _norm(existing.title):
        changes.append({'field': 'title', 'old': existing.title, 'new': title,
                        'evidence': title})
    location = (job_data.get('location') or '').strip()
    if location_changed(existing.location, location):
        changes.append({'field': 'location', 'old': existing.location, 'new': location,
                        'evidence': location})
    old_view, new_view = pf.material_view(old_facts), pf.material_view(new_facts)
    for field in _FACT_FIELDS:
        before, after = old_view.get(field), new_view.get(field)
        if before == after:
            continue
        if after is None and not full_text:
            continue
        if before is not None and after is not None and not (full_text or field == 'cohort'):
            # A different window read off a partial copy is not reliable
            # enough to call the employer's posting changed. The cohort is
            # the exception: it is usually in the title, which is complete.
            continue
        new_display = _display(new_facts, field)
        if (changes and changes[0]['field'] == 'title' and new_display
                and _norm(new_display) in _norm(title)):
            # "(December 2026 Grads)" added to the title also reads as a new
            # cohort and graduation window. One edit, one history row: the
            # title change carries it (and the conflict it introduces).
            continue
        changes.append({
            'field': field,
            'old': _display(old_facts, field),
            'new': new_display,
            'evidence': _evidence(new_facts, field) or _evidence(old_facts, field),
        })
    return changes, new_facts, full_text


def affects_application(job):
    """True when the user has acted on this job (applied or further)."""
    if getattr(job, 'is_applied', False):
        return True
    status = (getattr(job, 'application_status', None) or 'not_applied').lower()
    return status not in ('not_applied', 'saved', '')


def conflict_for(job):
    """The conflict a job now carries, from its (re)scored verdict and facts,
    or None. Same rules as the shortlist's conflict class."""
    from services import eligibility as elig

    facts = pf.load(job)
    grad = elig.graduation_date()
    earliest = elig.earliest_start_date()
    floor = earliest if earliest and grad and earliest > grad else grad
    found = []
    if grad:
        graduation = pf.graduation_fit(facts, (grad.year, grad.month))
        if graduation and graduation[0] == 'earlier':
            found.append(graduation[1])
    if floor:
        start = pf.start_fit(facts, (floor.year, floor.month))
        if start and start[0] == 'conflict':
            found.append(start[1])
    verdict = job.eligibility() if callable(getattr(job, 'eligibility', None)) else {}
    for name in ('authorization', 'opt', 'stem_opt', 'timing', 'degree'):
        check = ((verdict or {}).get('checks') or {}).get(name) or {}
        if check.get('status') == elig.FAIL and check.get('reason') not in found:
            found.append(check.get('reason'))
    return '; '.join(found) or None


def record(db_session, JobChange, job, changes, source=None, now=None):
    """Store the change rows (trimming the history) and stamp the job."""
    now = now or datetime.now(timezone.utc)
    applied = affects_application(job)
    rows = []
    for change in changes:
        row = JobChange(
            job_id=job.id, field=change['field'],
            old_value=(change.get('old') or '')[:2000] or None,
            new_value=(change.get('new') or '')[:2000] or None,
            evidence=(change.get('evidence') or '')[:2000] or None,
            source=source, affects_application=applied, detected_at=now,
        )
        db_session.add(row)
        rows.append(row)
    job.last_material_change_at = now
    db_session.flush()
    limit = max(1, int(getattr(Config, 'JOB_CHANGE_HISTORY_LIMIT', 20)))
    stale = (JobChange.query.filter_by(job_id=job.id)
             .order_by(JobChange.detected_at.desc(), JobChange.id.desc())
             .offset(limit).all())
    for row in stale:
        db_session.delete(row)
    return rows


def note_on_application(db_session, Application, ApplicationEvent, job, rows):
    """Add one history event per changed field to the job's application.

    Purely additive: the status (from/to are the current status), notes and
    earlier events are left exactly as they were.
    """
    application = Application.query.filter_by(job_id=job.id).first()
    if application is None:
        return 0
    for row in rows:
        detail = {
            'field': row.field, 'old': row.old_value, 'new': row.new_value,
            'conflict': row.conflict, 'change_id': row.id,
        }
        db_session.add(ApplicationEvent(
            application_id=application.id, event_type='posting_change',
            from_status=application.status, to_status=application.status,
            detail=json.dumps(detail),
        ))
    return len(rows)


def label(field):
    return FIELD_LABELS.get(field, field.replace('_', ' ').title())
