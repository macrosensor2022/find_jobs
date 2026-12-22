"""The apply destination: which employer link the Apply button opens, and the
evidence that it works.

``application_url_status`` (services/verification) is a page-level check:
the URL answered and showed no closure notice. That is not enough to put an
"Apply on employer site" button on a card (user brief, 2026-11-30). An HTTP
200 can be a generic careers page, another requisition, a job board posing as
the employer, or a Workday shell that renders anything. A destination is
``verified`` here only when the employer's own record or page shows four
things:

* **employer** -- the destination belongs to this employer;
* **requisition** -- it is this posting: same title, and the same requisition
  number when both sides publish one;
* **accepting** -- the board still lists it, no closing date has passed, and
  Workday's ``canApply`` / Ashby's ``isListed`` are not false;
* **application path** -- an application form (Greenhouse, Lever ``/apply``,
  Ashby ``/application``) or an employer posting page with an Apply button.

Relayed listings (Freehire, LinkedIn, Foorilla ...) are resolved to the
employer's posting through the relayed requisition reference, or by employer,
title and location against rows an employer source stored. Only the URL the
employer's own record publishes is used; a URL is never assembled from parts
(#5). A relay redirect that registers a visit as an application
(``UNCHECKED_LINK_PATTERNS``) is never fetched and never offered as a link. If
nothing is found the card says "Employer application link unverified" and
keeps the source listing for review.

A timeout is not evidence: the last known status is kept, the attempt is
counted and the destination is queued for a retry. Opening the link never
records an application; only the user does that.

Network work (``check``) runs on plain snapshots so it can run in worker
threads; every database write (``apply_result``) stays on the caller's thread.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

from config.settings import Config

logger = logging.getLogger(__name__)

VERIFIED = 'verified'
CLOSED = 'closed'
MISMATCH = 'mismatch'
GENERIC = 'generic_redirect'
JOB_BOARD = 'job_board'
NOT_FOUND = 'not_found'
BLOCKED = 'blocked'
UNREACHABLE = 'unreachable'
UNVERIFIED = 'unverified'
UNCHECKED = 'unchecked'

FORM, POSTING = 'application_form', 'employer_posting'

STATUS_LABELS = {
    VERIFIED: 'Verified on the employer site',
    CLOSED: 'Requisition closed — not accepting applications',
    MISMATCH: 'Link leads to a different posting',
    GENERIC: 'Link redirects to a generic careers page',
    JOB_BOARD: "Job-board link, not the employer's",
    NOT_FOUND: 'Employer application link unverified',
    BLOCKED: 'Employer site refused the automated check',
    UNREACHABLE: 'Temporary failure — retry queued',
    UNVERIFIED: 'Employer application link unverified',
    UNCHECKED: 'Not checked yet',
}
BUTTON_LABELS = {FORM: 'Apply on employer site', POSTING: 'Open employer posting'}

#: Retries after a timeout before the destination waits for the normal cadence.
RETRY_MAX = 3
RETRY_AFTER = timedelta(minutes=2)
#: How long a non-verified answer stands before it is asked again.
RECHECK_AFTER = timedelta(hours=12)

#: Relayed references that map onto an enrichment fetcher. Greenhouse, Lever
#: and Ashby are ``board:id`` (services/enrichment); these carry the host.
_UPSTREAM = {
    # "mastercard.wd1.myworkdayjobs.com/Campus:/job/Arlington-Virginia/..._R-285985"
    'workday': re.compile(r'^(?P<tenant>[a-z0-9\-]+)\.(?P<wd>wd\d+)\.myworkdayjobs\.com/'
                          r'(?P<site>[^:/]+):(?P<job>/job/.+)$', re.I),
    # "efds.fa.em5.oraclecloud.com/jobsearch:63057"
    'oracle': re.compile(r'^(?P<host>[a-z0-9\-]+\.fa(?:\.[a-z0-9\-]+)?\.oraclecloud\.com)/'
                         r'(?P<site>[^:/]+):(?P<job>[A-Za-z0-9_]+)$', re.I),
    # "Intuitive:744000154483468"
    'smartrecruiters': re.compile(r'^(?P<slug>[A-Za-z0-9_.\-]+):(?P<job>\d+)$'),
}

_COMPANY_STOP = frozenset({
    'inc', 'llc', 'ltd', 'corp', 'corporation', 'company', 'the', 'group', 'holdings',
    'technologies', 'technology', 'services', 'products', 'systems', 'international',
    'global', 'usa', 'and', 'plc', 'incorporated', 'limited', 'solutions'})
_TITLE_STOP = frozenset({'and', 'the', 'for', 'with', 'of', 'in', 'to', 'a', 'an'})
#: An Apply control on an employer posting page (raw, lower-cased HTML).
_APPLY_AFFORDANCE = re.compile(
    r'>\s*apply(?:\s+now|\s+for\s+this\s+(?:job|position|role)|\s+online)?\s*<'
    r'|\bapply\s+now\b|\bapply\s+for\s+this\s+(?:job|position|role)\b'
    r'|(?:id|name|class|data-[a-z\-]+)=["\'][^"\']*\bapply\b|href=["\'][^"\']*/apply\b'
    r'|<form[^>]+application')


def _now():
    return datetime.now(timezone.utc)


def _utc(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _iso(value):
    value = _utc(value)
    return value.isoformat() if value else None


def _load(raw):
    try:
        data = json.loads(raw) if raw else {}
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def is_job_board(url):
    """The URL is a job board's or relay's page, not the employer's."""
    lowered = (url or '').lower()
    return any(marker in lowered for marker in getattr(Config, 'RELAY_APPLY_URL_MARKERS', ()))


def records_visit(url):
    """Opening this relay link counts as an application on the relay's side."""
    return any(re.search(p, url or '', re.I)
               for p in getattr(Config, 'UNCHECKED_LINK_PATTERNS', ()))


# ---------------------------------------------------------------------------
# Matching
# ---------------------------------------------------------------------------

def _title_tokens(title):
    return [w for w in re.findall(r'[a-z0-9]+', (title or '').lower())
            if w not in _TITLE_STOP and (len(w) >= 2 or w.isdigit())]


def titles_match(ours, theirs):
    """Same posting title, allowing punctuation and word-order noise."""
    from services.dedupe import normalize_title
    if not ours or not theirs:
        return None
    if normalize_title(ours) == normalize_title(theirs):
        return True
    a, b = set(_title_tokens(ours)), set(_title_tokens(theirs))
    if not a or not b:
        return None
    return len(a & b) / len(a | b) >= 0.6


def _requisition(value):
    text = re.sub(r'[^a-z0-9]', '', str(value or '').lower())
    return text or None


def requisitions_match(ours, theirs):
    """True / False when both sides publish a requisition number, else None.
    Workday re-posts add a suffix ("R81860" vs "R81860-1")."""
    a, b = _requisition(ours), _requisition(theirs)
    if not a or not b:
        return None
    return a == b or a.startswith(b) or b.startswith(a)


def _company_tokens(company):
    return [w for w in re.findall(r'[a-z0-9]+', (company or '').lower())
            if len(w) >= 3 and w not in _COMPANY_STOP]


def employer_matches(company, url, record=None, body=None):
    """Does the destination belong to ``company``? None when we cannot tell."""
    from services.dedupe import is_undisclosed_company
    if not company or is_undisclosed_company(company):
        return False
    tokens = _company_tokens(company)
    if not tokens:
        return None
    parts = urlsplit(url or '')
    record = record or {}
    hay = ' '.join(str(x or '') for x in (
        parts.netloc, parts.path, record.get('company'), record.get('title'),
        (record.get('description') or '')[:20000], (body or '')[:200000])).lower()
    compact = re.sub(r'[^a-z0-9]', '', hay)
    return any(t in hay or t in compact for t in tokens)


def page_shows_posting(title, body):
    """``(title_ok, apply_ok)`` for an employer page we have no record for."""
    body = (body or '').lower()
    words = _title_tokens(title)
    title_ok = bool(words) and sum(1 for w in words if w in body) / len(words) >= 0.6
    return title_ok, bool(_APPLY_AFFORDANCE.search(body))


def link_kind(url, platform=None):
    """An application form we can link straight to, or the employer's
    posting page that carries the Apply button."""
    parts = urlsplit(url or '')
    host, path = parts.netloc.lower(), parts.path.rstrip('/').lower()
    if re.match(r'^(?:job-)?boards\.greenhouse\.io$', host) and re.search(r'/jobs/\d+$', path):
        return FORM            # the posting page is the application form
    if host == 'jobs.lever.co' and path.endswith('/apply'):
        return FORM
    if host == 'jobs.ashbyhq.com' and path.endswith('/application'):
        return FORM
    return POSTING


# ---------------------------------------------------------------------------
# Snapshot (main thread) -> check (any thread) -> apply_result (main thread)
# ---------------------------------------------------------------------------

_SNAPSHOT_FIELDS = ('id', 'title', 'company', 'location', 'requisition_id', 'application_url',
                    'job_url', 'employer_apply_url', 'source', 'source_upstream',
                    'source_upstream_id', 'apply_link_status')


def snapshot(job, employer_listings=None):
    """A plain dict of what ``check`` needs, safe to hand to a thread."""
    data = {name: getattr(job, name, None) for name in _SNAPSHOT_FIELDS}
    data['employer_listings'] = list(employer_listings or [])
    return data


def find_employer_listings(Job, job, limit=3):
    """Employer-sourced rows we already hold for the same employer, title and
    a compatible location -- the "by employer, title and location" lookup
    for a relayed listing that carries no usable requisition reference."""
    from services.dedupe import _locations_compatible, normalize_company, normalize_title
    if not job.company or not job.title:
        return []
    company, title = normalize_company(job.company), normalize_title(job.title)
    rows = (Job.query.filter(Job.id != job.id, Job.duplicate_of_id.is_(None),
                             Job.company.ilike(job.company))
            .limit(200).all())
    urls = []
    for row in rows:
        url = row.employer_apply_url if row.apply_link_status == VERIFIED else row.application_url
        if (not url or is_job_board(url) or (row.application_url_status or '') == 'dead'
                or normalize_company(row.company) != company
                or normalize_title(row.title) != title
                or not _locations_compatible(row.location, job.location)):
            continue
        if url not in urls:
            urls.append(url)
    return urls[:limit]


def _session():
    import requests

    from scrapers.base_scraper import _SSL_VERIFY
    from services.verification import _HEADERS
    session = requests.Session()
    session.verify = _SSL_VERIFY
    session.headers.update(_HEADERS)
    return session


def _upstream_reference(snap):
    """``(platform, slug, job_id)`` from a relayed requisition reference."""
    from services import enrichment
    found = enrichment.identify_job({**snap, 'application_url': None, 'job_url': None})
    if found:
        return found[:3]
    platform = (snap.get('source_upstream') or '').lower()
    pattern = _UPSTREAM.get(platform)
    match = pattern.match((snap.get('source_upstream_id') or '').strip()) if pattern else None
    if not match:
        return None
    if platform == 'workday':
        return ('workday', f"{match.group('tenant')}|{match.group('wd')}|{match.group('site')}",
                match.group('job'))
    if platform == 'oracle':
        return 'oracle', f"{match.group('host')}|{match.group('site')}", match.group('job')
    return 'smartrecruiters', match.group('slug'), match.group('job')


def _fetch(session, identified):
    """``(record, error)`` -- the employer's own ATS record, or why not."""
    from services import enrichment
    platform, slug, job_id = identified
    try:
        return enrichment.FETCHERS[platform](session, slug, job_id), None
    except Exception as exc:                       # network, TLS, bad JSON
        message = f'{type(exc).__name__}: {exc}'[:200]
        blocked = any(f'{code} Client Error' in message for code in enrichment.BLOCKED_STATUS)
        return None, {'kind': 'blocked' if blocked else 'failed', 'message': message}


def check(snap, session=None, now=None):
    """Find and check the apply destination for one snapshot. Network only;
    never writes. Returns ``{status, url, kind, platform, via, detail,
    checks, source_listing, record, http_status}``."""
    from services import enrichment, verification

    now = now or _now()
    http = session or _session()
    listing = snap.get('application_url') or snap.get('job_url')
    result = {'status': None, 'url': None, 'kind': None, 'platform': None, 'via': None,
              'detail': None, 'checks': {}, 'source_listing': None, 'record': None,
              'http_status': None, 'checked_at': now.isoformat()}

    def done(status, detail, **extra):
        result.update(status=status, detail=detail, **extra)
        return result

    stored = snap.get('employer_apply_url') or listing
    if not stored:
        return done(NOT_FOUND, 'No application link stored')

    record, error, identified = None, None, None
    if is_job_board(stored):
        result['source_listing'] = listing
        destination = None
        reference = _upstream_reference(snap)
        if reference:
            record, error = _fetch(http, reference)
            if record and record.get('closed'):
                return done(CLOSED, "The employer's board is live but no longer lists this "
                                    'requisition', platform=reference[0], via='requisition')
            if record and titles_match(snap.get('title'), record.get('title')) is False:
                result['checks']['requisition'] = {
                    'ok': False, 'detail': f'Relayed reference names "{record.get("title")}"'}
                record = None
            elif record:
                destination = record.get('apply_url') or record.get('official_url')
                identified = reference
                result['via'] = 'requisition'
                if not destination:
                    record = None
        if not destination and snap.get('employer_listings'):
            destination = snap['employer_listings'][0]
            result['via'] = 'employer_listing'
            record = None
        if not destination:
            why = ('the relayed requisition could not be read ('
                   + error['message'] + ')') if error else (
                'no requisition reference or employer posting matched by employer, title '
                'and location')
            return done(NOT_FOUND, 'Employer application link unverified — ' + why
                        + '; the source listing is kept for review')
        if is_job_board(destination):
            return done(JOB_BOARD, 'The only link found is a job board, not the employer',
                        url=destination)
    else:
        destination = stored
        result['via'] = 'stored'

    if identified is None:
        identified = enrichment.identify(destination)
        if identified and record is None:
            record, error = _fetch(http, identified)
    platform = identified[0] if identified else None
    result['platform'] = platform

    if record:
        result['record'] = {k: record.get(k) for k in ('title', 'requisition_id', 'official_url',
                                                       'apply_url', 'accepting')}
        if record.get('closed'):
            return done(CLOSED, "The employer's board is live but no longer lists this "
                                'requisition', url=destination)
        if record.get('accepting') is False:
            return done(CLOSED, "The employer's record says it is not accepting applications",
                        url=destination)
        closing = _utc(record.get('closing_date'))
        if closing and closing + timedelta(days=1) <= now:
            return done(CLOSED, f'Applications closed {closing.date().isoformat()}',
                        url=destination)
        req_ok = requisitions_match(snap.get('requisition_id'), record.get('requisition_id'))
        if req_ok is False:
            return done(MISMATCH, f'Requisition {record.get("requisition_id")} on the employer '
                                  f'site, not {snap.get("requisition_id")}', url=destination)
        title_ok = titles_match(snap.get('title'), record.get('title'))
        renamed = None
        if title_ok is False:
            if result['via'] != 'stored':
                # Found from a relay or another listing: a different title
                # means a different posting.
                return done(MISMATCH, f'The employer record is "{record.get("title")}", not '
                                      f'"{snap.get("title")}"', url=destination)
            # Read through the employer URL we hold, so it *is* this
            # requisition; the employer renamed it (Veeva's "... - ADP",
            # Dell's "Senior Analyst, ..."). Shown, never hidden.
            renamed = record.get('title')
            result['renamed_to'] = renamed
        if req_ok:
            detail = f'Requisition {record.get("requisition_id")} matches'
        elif renamed:
            detail = 'Same posting at this employer URL'
        else:
            detail = f'Title matches "{record.get("title")}"' + (
                '' if record.get('requisition_id') else
                '; the employer publishes no requisition number')
        if renamed:
            detail += f'; the employer now titles it "{renamed}"'
        result['checks']['requisition'] = {'ok': True, 'detail': detail}
        result['checks']['accepting'] = {
            'ok': True, 'detail': ('Employer record says it accepts applications'
                                   if record.get('accepting') else
                                   "Listed on the employer's board"
                                   + (f'; closes {closing.date().isoformat()}' if closing else ''))}
        # The employer's own direct form outranks the posting page we stored.
        direct = record.get('apply_url') or record.get('official_url')
        if direct and not is_job_board(direct):
            destination = direct

    page = verification.verify_url(destination, session=http, keep_body=record is None)
    result['http_status'] = page.get('http_status')
    page_status = page.get('url_status')
    if page_status == 'dead':
        return done(CLOSED, page.get('detail'), url=destination)
    if page_status == 'redirected':
        return done(GENERIC, page.get('detail'), url=destination)
    if page_status in ('unverified', 'unknown'):
        return done(UNREACHABLE, page.get('detail') or 'The page could not be reached',
                    url=destination)

    body = page.get('body')
    employer = employer_matches(snap.get('company'), destination, record, body)
    result['checks']['employer'] = {
        'ok': employer is not False,
        'detail': ('Destination belongs to ' + (snap.get('company') or 'the employer')
                   if employer else 'Could not confirm the destination belongs to '
                   + (snap.get('company') or 'the employer'))}
    if page_status == 'blocked' and not record:
        return done(BLOCKED, page.get('detail'), url=destination)
    if not record:
        title_ok, apply_ok = page_shows_posting(snap.get('title'), body)
        result['checks']['requisition'] = {
            'ok': title_ok, 'detail': 'Page shows this title' if title_ok else
            'Page does not show this title'}
        result['checks']['accepting'] = {'ok': True, 'detail': 'Page answered with no closure '
                                                              'notice'}
        result['checks']['application_path'] = {
            'ok': apply_ok, 'detail': 'Page has an Apply control' if apply_ok else
            'No Apply control found on the page'}
        if not (title_ok and apply_ok):
            if error and error['kind'] == 'blocked':
                # The employer's ATS refused our read (a WAF, #25) and its
                # page renders client-side: an access limit, not evidence.
                return done(BLOCKED, "The employer's ATS refused the automated check "
                                     f"({error['message'].split(':', 2)[1].strip()}); open the "
                                     'posting to confirm it', url=destination)
            return done(UNVERIFIED, f'HTTP {page.get("http_status")} answered, but the page does '
                                    'not show this requisition with an Apply path',
                        url=destination)
    if employer is False:
        return done(UNVERIFIED, result['checks']['employer']['detail'], url=destination)

    kind = link_kind(destination, platform)
    if record:
        result['checks']['application_path'] = {
            'ok': True, 'detail': ('Application form' if kind == FORM else
                                   "Employer posting page with the employer's Apply button")}
    note = (' (the page refused an automated read; the employer record confirms it)'
            if page_status == 'blocked' else '')
    return done(VERIFIED, ('Employer application form verified' if kind == FORM else
                           'Employer posting verified') + note, url=destination, kind=kind)


def apply_result(job, result, now=None):
    """Write one check onto ``job``. A timeout keeps the last known status."""
    from services import enrichment

    now = now or _now()
    status = result.get('status')
    previous = _load(job.apply_link_detail)
    job.apply_link_checked_at = now
    if status == UNREACHABLE:
        attempts = int(previous.get('attempts') or 0) + 1
        previous.update(retry_pending=attempts <= RETRY_MAX, attempts=attempts,
                        last_error=result.get('detail'), last_attempt_at=now.isoformat())
        if job.apply_link_status in (None, UNCHECKED, UNREACHABLE):
            job.apply_link_status = UNREACHABLE
        job.apply_link_detail = json.dumps(previous)
        return job

    job.apply_link_status = status
    job.apply_link_kind = result.get('kind') if status == VERIFIED else None
    job.apply_link_detail = json.dumps({
        'detail': result.get('detail'), 'checks': result.get('checks') or {},
        'platform': result.get('platform'), 'via': result.get('via'),
        'http_status': result.get('http_status'), 'record': result.get('record'),
        'source_listing': result.get('source_listing'), 'renamed_to': result.get('renamed_to'),
        'retry_pending': False, 'attempts': 0,
    }, default=str)
    if result.get('url') and status in (VERIFIED, CLOSED, MISMATCH, GENERIC):
        job.employer_apply_url = result['url']
    elif status in (NOT_FOUND, JOB_BOARD):
        job.employer_apply_url = None
    if status == VERIFIED:
        job.apply_link_verified_at = now
    record = result.get('record') or {}
    if record.get('requisition_id') and status == VERIFIED:
        enrichment._record_posting_ids(job, {'requisition_id': record['requisition_id'],
                                             'closing_date': None})

    # Mirror what the destination proved about the stored link itself, so
    # the lifecycle (CLOSED on a dead link) and the gate agree with the card.
    same = result.get('url') and result['url'] == job.application_url
    if status == CLOSED and (same or result.get('via') == 'requisition'):
        job.application_url_status = 'dead'
        job.verification_status = 'expired'
        job.is_expired = True
        job.last_verified_at = now
        job.application_url_checked_at = now
    elif status == GENERIC and same:
        job.application_url_status = 'redirected'
        job.application_url_checked_at = now
    elif status == VERIFIED and same:
        job.application_url_status = 'verified'
        job.verification_status = 'active'
        job.last_verified_at = now
        job.application_url_checked_at = now
    return job


def summary(job):
    """The card's view of the destination. ``verified`` is the only state
    that enables the employer button."""
    detail = _load(getattr(job, 'apply_link_detail', None))
    status = getattr(job, 'apply_link_status', None) or UNCHECKED
    listing = job.application_url or job.job_url
    relay = is_job_board(listing)
    employer_url = getattr(job, 'employer_apply_url', None)
    verified = status == VERIFIED and bool(employer_url)
    kind = getattr(job, 'apply_link_kind', None) if verified else None
    url = employer_url or (None if relay else listing)
    label = STATUS_LABELS.get(status, status)
    if status == UNCHECKED and relay:
        label = STATUS_LABELS[NOT_FOUND] + ' — not checked yet'
    return {
        'status': status,
        'status_label': label,
        'verified': verified,
        'url': url,
        'kind': kind,
        'button_label': BUTTON_LABELS.get(kind) if verified else None,
        'checked_at': _iso(getattr(job, 'apply_link_checked_at', None)),
        'verified_at': _iso(getattr(job, 'apply_link_verified_at', None)),
        'detail': detail.get('detail') or detail.get('last_error'),
        'checks': detail.get('checks') or {},
        'via': detail.get('via'),
        'renamed_to': detail.get('renamed_to'),
        'retry_pending': bool(detail.get('retry_pending')),
        'attempts': int(detail.get('attempts') or 0),
        'source_listing': ({'url': None if records_visit(listing) else listing,
                            'host': urlsplit(listing).netloc,
                            'records_visit': records_visit(listing)}
                           if relay and listing else None),
        'page_status': job.application_url_status or 'unknown',
    }


def needs_check(job, now=None):
    """Is this destination due for a (re)check?"""
    now = now or _now()
    status = getattr(job, 'apply_link_status', None)
    checked = _utc(getattr(job, 'apply_link_checked_at', None))
    if not (job.application_url or job.job_url):
        return False
    if status in (None, UNCHECKED) or checked is None:
        return True
    detail = _load(job.apply_link_detail)
    if detail.get('retry_pending'):
        return now - checked >= RETRY_AFTER
    if status == CLOSED:
        return False                 # stays closed until the posting is rediscovered
    if status == VERIFIED:
        verified = _utc(job.apply_link_verified_at) or checked
        return now - verified >= timedelta(hours=Config.VERIFY_STALE_AFTER_HOURS)
    return now - checked >= RECHECK_AFTER


def _safe_check(snap):
    try:
        return check(snap)
    except Exception as exc:                       # reported, never raised
        logger.warning('Apply-link check crashed on job %s: %s', snap.get('id'), exc)
        return {'status': UNREACHABLE, 'detail': f'{type(exc).__name__}: {exc}'[:200]}


def check_jobs(jobs, db_session, Job=None, rescore=True, progress=None):
    """Check a batch: snapshots here, network in a small pool, writes here."""
    from concurrent.futures import ThreadPoolExecutor

    jobs = list(jobs)
    snaps = [snapshot(job, find_employer_listings(Job, job)
                      if Job is not None and is_job_board(job.application_url or job.job_url)
                      and not job.employer_apply_url else None)
             for job in jobs]
    stats = {}
    workers = max(1, min(int(getattr(Config, 'VERIFY_CONCURRENCY', 6)), len(jobs) or 1))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='apply-link') as pool:
        futures = [pool.submit(_safe_check, snap) for snap in snaps]
        for index, (job, future) in enumerate(zip(jobs, futures), start=1):
            result = future.result()
            apply_result(job, result)
            stats[result.get('status')] = stats.get(result.get('status'), 0) + 1
            if progress:
                progress(index, len(jobs))
    db_session.commit()
    if rescore and jobs and Job is not None:
        # The eligibility gate reads the destination (services/eligibility).
        from backend.models import Preference, WatchlistCompany
        from services.rescore import rescore_jobs
        rescore_jobs(db_session, {'Job': Job, 'WatchlistCompany': WatchlistCompany,
                                  'Preference': Preference}, jobs)
        db_session.commit()
    stats['checked'] = len(jobs)
    logger.info('APPLY LINK CHECKS %s', stats)
    return stats


# ---------------------------------------------------------------------------
# Background checks behind the Today page
# ---------------------------------------------------------------------------
# The shortlist renders from what is stored; the destinations its cards need
# are then checked here, off the request thread, and the page re-reads the
# shortlist when the batch is done.

_lock = threading.Lock()
_state = {'running': False, 'started_at': None, 'finished_at': None, 'total': 0,
          'done': 0, 'stats': None, 'error': None}


def background_status():
    with _lock:
        return dict(_state)


#: Shortlist sections whose cards need a working destination, best first.
_SECTIONS = (('groups', 'confirmed'), ('groups', 'likely'), ('groups', 'early_career'),
             (None, 'already_applied'), (None, 'restricted_leads'), ('groups', 'conflict'),
             (None, 'other_roles'))


def ids_to_check(Job, payload, limit=None, now=None):
    """Shortlist jobs whose destination is unchecked, stale or due a retry."""
    limit = limit or int(getattr(Config, 'APPLY_LINK_CHECK_BUDGET', 15))
    seen, out = set(), []
    for group, name in _SECTIONS:
        items = (payload.get(group) or {}).get(name) if group else payload.get(name)
        for item in items or []:
            if item['id'] in seen:
                continue
            seen.add(item['id'])
            job = Job.query.session.get(Job, item['id'])
            if job is not None and needs_check(job, now=now):
                out.append(job.id)
            if len(out) >= limit:
                return out
    return out


def start_background(app, job_ids):
    """Check ``job_ids`` in a daemon thread unless a batch is already running.
    Never during tests: the suite is hermetic (no sockets)."""
    if getattr(Config, 'TESTING_MODE', False) or not job_ids:
        return background_status()
    with _lock:
        if _state['running']:
            return dict(_state)
        _state.update(running=True, started_at=_now().isoformat(), finished_at=None,
                      total=len(job_ids), done=0, stats=None, error=None)

    def run():
        try:
            with app.app_context():
                from backend.models import Job, db
                jobs = Job.query.filter(Job.id.in_(list(job_ids))).all()

                def progress(done, total):
                    with _lock:
                        _state['done'] = done
                stats = check_jobs(jobs, db.session, Job, progress=progress)
                with _lock:
                    _state['stats'] = stats
                db.session.remove()
        except Exception as exc:
            logger.exception('Background apply-link checks failed')
            with _lock:
                _state['error'] = f'{type(exc).__name__}: {exc}'[:200]
        finally:
            with _lock:
                _state.update(running=False, finished_at=_now().isoformat())

    threading.Thread(target=run, daemon=True, name='apply-link-checks').start()
    return background_status()
