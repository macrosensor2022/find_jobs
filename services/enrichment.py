"""Description enrichment from the employer's own ATS (Phase 6).

689 of 882 stored postings have no usable description, which pins their
candidate-match score into a 53-58 band and holds them at REVIEW as
provisional. The text is not missing from the world — it is missing from
*our* copy. Those jobs already carry a real Greenhouse / Lever / Ashby /
SmartRecruiters / Workday apply URL, and every one of those platforms exposes
the authoritative posting through a public JSON API.

Workday carries particular weight: 265 stored postings point at it, and they
are the traditional employers — insurance, utilities, health systems,
manufacturers, universities, food producers — whose early-career Database and
Analytics roles never appear on the startup ATSs. Its list endpoint reports
only a relative age ("Posted 30+ Days Ago"), which cannot become a date
without inventing precision, so only the detail endpoint's ``startDate`` is
used.

This module fetches that record and fills in what we did not have.

Rules it holds to
-----------------
* **Never manufacture text.** If the API returns nothing usable, the job is
  left exactly as it was and the attempt is recorded as ``empty``.
* **``updated_at`` is never a posting date.** Greenhouse exposes both
  ``first_published`` and ``updated_at``; only the former can become
  ``date_posted``. An employer touching a posting today does not mean it was
  posted today. Lever's ``createdAt`` and Ashby's ``publishedAt`` are the
  equivalent create-time fields.
* **A live board that 404s a job means the job is gone.** That is real
  evidence, so the apply URL is marked ``dead`` and the lifecycle engine
  moves the row to CLOSED. We distinguish it from a board-level outage,
  which tells us nothing about the job.
* **Provenance is preserved.** ``job.source`` keeps naming who discovered the
  posting; enrichment records itself separately in ``description_source``.
* **Nothing is deleted.** Enrichment only ever adds or corrects fields on an
  existing row.
* **Longer is not automatically better.** A fetched description replaces the
  stored one only when the stored one is unusable or the fetched one is
  materially richer, so a good description is never overwritten by a stub.
"""

import json
import logging
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from config.settings import Config
from services.text_utils import clean_html

logger = logging.getLogger(__name__)

#: Outcomes recorded per attempt. Each is distinct on purpose — "the board is
#: down" and "the job is gone" must never be conflated.
ENRICHED = 'enriched'          # got a real description
UNCHANGED = 'unchanged'        # fetched fine, nothing better than what we hold
GONE = 'gone'                  # live board, job 404 -> the posting is closed
UNSUPPORTED = 'unsupported'    # no parser for this ATS
FAILED = 'failed'              # network/board error; tells us nothing about the job
BLOCKED = 'blocked'            # the host refused us (403/429) — access, not absence
EMPTY = 'empty'                # API returned no usable description

OUTCOMES = (ENRICHED, UNCHANGED, GONE, UNSUPPORTED, FAILED, BLOCKED, EMPTY)

#: Status codes that mean "we were refused", not "the job is gone". Several
#: Workday tenants (Citi, Mass General Brigham, Tyson Foods, Applied
#: Materials) sit behind a WAF that returns 403 to automated clients. That is
#: an access limitation on our side and must never be read as evidence about
#: the posting, so it gets its own outcome instead of hiding inside `failed`.
BLOCKED_STATUS = (401, 403, 429)

#: A fetched description has to beat the stored one by this much before it
#: replaces it, so a richer record is never traded for a thinner one.
MIN_IMPROVEMENT_CHARS = 200


# ---------------------------------------------------------------------------
# URL parsing — which ATS, which board, which job
# ---------------------------------------------------------------------------
_PATTERNS = (
    # https://job-boards.greenhouse.io/{slug}/jobs/{id}  (also boards.*)
    ('greenhouse', re.compile(
        r'^(?:job-)?boards\.greenhouse\.io$'), re.compile(
        r'^/(?P<slug>[^/]+)/jobs/(?P<job_id>\d+)')),
    # https://jobs.lever.co/{slug}/{uuid}[/apply]
    ('lever', re.compile(r'^jobs\.lever\.co$'), re.compile(
        r'^/(?P<slug>[^/]+)/(?P<job_id>[0-9a-f-]{16,})')),
    # https://jobs.ashbyhq.com/{slug}/{uuid}[/application]
    ('ashby', re.compile(r'^jobs\.ashbyhq\.com$'), re.compile(
        r'^/(?P<slug>[^/]+)/(?P<job_id>[0-9a-f-]{16,})')),
    # https://jobs.smartrecruiters.com/{company}/{id}
    ('smartrecruiters', re.compile(r'^jobs\.smartrecruiters\.com$'), re.compile(
        r'^/(?P<slug>[^/]+)/(?P<job_id>\d+)')),
)

#: Workday is matched separately because its identity lives in the *host*
#: (the tenant) as well as the path (the site + job path), and an optional
#: locale segment sits in between.
#:
#:   https://aoins.wd5.myworkdayjobs.com/AutoOwners/job/Lansing-MI/BI-Dev_R_1
#:   https://crowe.wd12.myworkdayjobs.com/en-US/external_careers/job/...
_WORKDAY_HOST = re.compile(r'^(?P<tenant>[a-z0-9\-]+)\.(?P<wd>wd\d+)'
                           r'\.myworkdayjobs\.com$', re.I)
_WORKDAY_PATH = re.compile(
    r'^(?:/(?P<locale>[a-z]{2}-[A-Z]{2}))?/(?P<site>[^/]+)(?P<job>/job/.+)$')

#: Oracle Recruiting Cloud (Oracle HCM) candidate sites. Universities, health
#: systems and manufacturers relayed by Freehire use it (UCSF, Stanford, Mayo
#: Clinic, Ford, Fortinet) and, without a reader, those rows stayed relayed
#: previews forever. Identity is the host plus the site number in the path:
#:
#:   https://eeho.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/jobsearch/job/348228
_ORACLE_HOST = re.compile(r'^[a-z0-9\-]+\.fa(?:\.[a-z0-9\-]+)?\.oraclecloud\.com$', re.I)
_ORACLE_PATH = re.compile(
    r'^/hcmUI/CandidateExperience/[a-z]{2}(?:-[A-Z]{2})?/sites/(?P<site>[^/]+)'
    r'/(?:job|requisitions/preview)/(?P<job_id>[A-Za-z0-9_]+)')


def identify(url):
    """``(platform, slug, job_id)`` for a supported ATS URL, else ``None``.

    Only URLs we can turn into an authoritative API call are claimed. A
    Workday or iCIMS link is left alone rather than guessed at.
    """
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = (parts.netloc or '').lower()

    workday_host = _WORKDAY_HOST.match(host)
    if workday_host:
        workday_path = _WORKDAY_PATH.match(parts.path or '')
        if workday_path:
            # slug carries everything the API call needs.
            slug = (f"{workday_host.group('tenant')}|{workday_host.group('wd')}"
                    f"|{workday_path.group('site')}")
            return 'workday', slug, workday_path.group('job')

    if _ORACLE_HOST.match(host):
        oracle_path = _ORACLE_PATH.match(parts.path or '')
        if oracle_path:
            return 'oracle', f"{host}|{oracle_path.group('site')}", oracle_path.group('job_id')

    for platform, host_re, path_re in _PATTERNS:
        if not host_re.match(host):
            continue
        match = path_re.match(parts.path or '')
        if match:
            return platform, match.group('slug'), match.group('job_id')
    return None


# ---------------------------------------------------------------------------
# Date handling — create-time only, never update-time
# ---------------------------------------------------------------------------
def _iso_to_utc(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _epoch_ms_to_utc(value):
    try:
        return datetime.fromtimestamp(int(value) / 1000.0, tz=timezone.utc)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


# ---------------------------------------------------------------------------
# Per-platform fetchers. Each returns a normalized dict or raises.
# ---------------------------------------------------------------------------
def _payload(description, posted_at, title=None, company=None, location=None,
             closed=False, requisition_id=None, closing_date=None,
             official_url=None, apply_url=None, accepting=None):
    return {
        # The employer's own URLs for the posting and its application form, as
        # the record states them -- never assembled from parts (#5). Used by
        # services/apply_link; enrichment itself ignores them.
        'official_url': official_url,
        'apply_url': apply_url,
        # True / False when the record says whether it takes applications
        # (Workday ``canApply``, Ashby ``isListed``), else None.
        'accepting': accepting,
        'description': description,
        # The employer's own create-time. Never `updated_at`.
        'posted_at': posted_at,
        'title': title,
        'company': company,
        'location': location,
        'closed': closed,
        # As the employer's ATS publishes them; None when it does not.
        'requisition_id': (str(requisition_id).strip()[:64] or None)
                          if requisition_id is not None else None,
        'closing_date': closing_date,
    }


def _fetch_greenhouse(session, slug, job_id):
    url = (f'https://boards-api.greenhouse.io/v1/boards/{slug}'
           f'/jobs/{job_id}?content=true')
    response = session.get(url, timeout=25)
    if response.status_code == 404:
        # Is the board itself alive? Only then does a 404 mean the job is gone.
        board = session.get(
            f'https://boards-api.greenhouse.io/v1/boards/{slug}/jobs',
            timeout=25)
        return _payload(None, None, closed=(board.status_code == 200))
    response.raise_for_status()
    data = response.json()
    location = (data.get('location') or {}).get('name')
    return _payload(
        description=clean_html(data.get('content') or ''),
        # `first_published` is the posting date. `updated_at` is deliberately
        # ignored — an edit is not a repost.
        posted_at=_iso_to_utc(data.get('first_published')),
        title=data.get('title'), location=location,
        requisition_id=data.get('requisition_id'),
        closing_date=_iso_to_utc(data.get('application_deadline')),
        official_url=data.get('absolute_url'),
    )


def _fetch_lever(session, slug, job_id):
    url = f'https://api.lever.co/v0/postings/{slug}/{job_id}?mode=json'
    response = session.get(url, timeout=25)
    if response.status_code in (404, 400):
        board = session.get(
            f'https://api.lever.co/v0/postings/{slug}?mode=json', timeout=25)
        return _payload(None, None, closed=(board.status_code == 200))
    response.raise_for_status()
    data = response.json()
    categories = data.get('categories') or {}
    return _payload(
        description=clean_html(data.get('descriptionPlain')
                               or data.get('description') or ''),
        posted_at=_epoch_ms_to_utc(data.get('createdAt')),
        title=data.get('text'), location=categories.get('location'),
        official_url=data.get('hostedUrl'), apply_url=data.get('applyUrl'),
    )


def _fetch_ashby(session, slug, job_id):
    # Ashby has no single-job endpoint; the board carries every posting.
    response = session.get(
        f'https://api.ashbyhq.com/posting-api/job-board/{slug}', timeout=25)
    if response.status_code == 404:
        return _payload(None, None, closed=False)   # board gone, not the job
    response.raise_for_status()
    jobs = (response.json() or {}).get('jobs') or []
    for item in jobs:
        if str(item.get('id')) == str(job_id):
            return _payload(
                description=clean_html(item.get('descriptionPlain')
                                       or item.get('descriptionHtml') or ''),
                posted_at=_iso_to_utc(item.get('publishedAt')),
                title=item.get('title'), location=item.get('location'),
                official_url=item.get('jobUrl'), apply_url=item.get('applyUrl'),
                accepting=item.get('isListed'),
            )
    # Board answered and the posting is not on it any more.
    return _payload(None, None, closed=True)


def _fetch_smartrecruiters(session, slug, job_id):
    url = f'https://api.smartrecruiters.com/v1/companies/{slug}/postings/{job_id}'
    response = session.get(url, timeout=25)
    if response.status_code == 404:
        board = session.get(
            f'https://api.smartrecruiters.com/v1/companies/{slug}/postings',
            timeout=25)
        return _payload(None, None, closed=(board.status_code == 200))
    response.raise_for_status()
    data = response.json()
    job_ad = (data.get('jobAd') or {}).get('sections') or {}

    def section(name):
        return clean_html((job_ad.get(name) or {}).get('text') or '')

    description = ' '.join(filter(None, (
        section('companyDescription'), section('jobDescription'),
        section('qualifications'), section('additionalInformation'))))
    location = (data.get('location') or {}).get('city')
    return _payload(
        description=description.strip(),
        posted_at=_iso_to_utc(data.get('releasedDate')
                              or data.get('createdOn')),
        title=data.get('name'), location=location,
        official_url=data.get('postingUrl'), apply_url=data.get('applyUrl'),
        accepting=data.get('active'),
    )


def _fetch_workday(session, slug, job_path):
    """Workday's CXS API — the employer's own posting record.

    The list endpoint only exposes a *relative* ``postedOn`` ("Posted 30+ Days
    Ago"), which cannot become a date without inventing precision. The detail
    endpoint exposes ``startDate`` as a real calendar date, so only that is
    used.

    Workday matters disproportionately here: 265 stored postings point at it,
    and they are the traditional employers — insurance, utilities, health
    systems, manufacturers, universities — whose early-career Database and
    Analytics roles never appear on the startup ATSs.
    """
    tenant, wd, site = slug.split('|', 2)
    url = (f'https://{tenant}.{wd}.myworkdayjobs.com'
           f'/wday/cxs/{tenant}/{site}{job_path}')
    response = session.get(url, timeout=25,
                           headers={'Accept': 'application/json'})
    if response.status_code == 404:
        # Is the site itself alive? Only then is the posting genuinely gone.
        probe = session.post(
            f'https://{tenant}.{wd}.myworkdayjobs.com'
            f'/wday/cxs/{tenant}/{site}/jobs',
            json={'appliedFacets': {}, 'limit': 1, 'offset': 0,
                  'searchText': ''},
            timeout=25, headers={'Accept': 'application/json'})
        return _payload(None, None, closed=(probe.status_code == 200))
    response.raise_for_status()
    info = (response.json() or {}).get('jobPostingInfo') or {}
    return _payload(
        description=clean_html(info.get('jobDescription') or ''),
        # A real calendar date. `postedOn` is relative and never used.
        posted_at=_iso_to_utc(info.get('startDate')),
        title=info.get('title'), location=info.get('location'),
        requisition_id=info.get('jobReqId'),
        # The posting's own end date, when the employer set one.
        closing_date=_iso_to_utc(info.get('endDate')),
        official_url=info.get('externalUrl'), accepting=info.get('canApply'),
    )


def _oracle_flex_text(item):
    """Oracle's per-requisition fields as ``Prompt: Value`` lines.

    UCSF publishes "Employee Class: Limited Appt" and "FTE%: 15" only here,
    so leaving them out would let a 15% limited appointment read as an
    ordinary full-time role.
    """
    lines = []
    for field in item.get('requisitionFlexFields') or []:
        prompt, value = (field.get('Prompt') or '').strip(), (field.get('Value') or '').strip()
        if prompt and value:
            lines.append(f'{prompt}: {value}.')
    return ' '.join(lines)


def _fetch_oracle(session, slug, job_id):
    """Oracle Recruiting Cloud's public candidate-experience API.

    It is what the career site itself calls; no login. Only
    ``ExternalPostedStartDate`` -- when the requisition was published to the
    external site -- may become the posting date.
    """
    host, site = slug.split('|', 1)
    base = f'https://{host}/hcmRestApi/resources/latest'
    response = session.get(
        f'{base}/recruitingCEJobRequisitionDetails?expand=all&onlyData=true'
        f'&finder=ById;Id=%22{job_id}%22,siteNumber={site}',
        timeout=25, headers={'Accept': 'application/json'})
    response.raise_for_status()
    items = (response.json() or {}).get('items') or []
    if not items:
        # Gone only if the site itself still lists requisitions; an empty
        # answer from a site we cannot read says nothing about the posting.
        probe = session.get(
            f'{base}/recruitingCEJobRequisitions?onlyData=true&expand=requisitionList'
            f'&finder=findReqs;siteNumber={site},limit=1',
            timeout=25, headers={'Accept': 'application/json'})
        listed = probe.status_code == 200 and any(
            (entry.get('requisitionList') or [])
            for entry in (probe.json() or {}).get('items') or [])
        return _payload(None, None, closed=listed)
    item = items[0]
    description = ' '.join(filter(None, (
        clean_html(item.get('ExternalDescriptionStr') or ''),
        clean_html(item.get('ExternalResponsibilitiesStr') or ''),
        clean_html(item.get('ExternalQualificationsStr') or ''),
        _oracle_flex_text(item),
    )))
    return _payload(
        description=description.strip(),
        posted_at=_iso_to_utc(item.get('ExternalPostedStartDate')),
        title=item.get('Title'), location=item.get('PrimaryLocation'),
        requisition_id=item.get('RequisitionNumber') or item.get('Id'),
        closing_date=_iso_to_utc(item.get('ExternalPostedEndDate')),
    )


FETCHERS = {
    'workday': _fetch_workday,
    'oracle': _fetch_oracle,
    'greenhouse': _fetch_greenhouse,
    'lever': _fetch_lever,
    'ashby': _fetch_ashby,
    'smartrecruiters': _fetch_smartrecruiters,
}

SUPPORTED_PLATFORMS = tuple(FETCHERS)


# ---------------------------------------------------------------------------
# Enriching one job
# ---------------------------------------------------------------------------
def candidate_url(job):
    """The URL to enrich from — the apply link, falling back to the listing."""
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    return get('application_url') or get('job_url')


#: ``description_source`` values that mark the stored body as a truncated
#: *preview* relayed from the employer's posting. Freehire's search endpoint
#: returns roughly the first thousand characters — long enough to clear
#: MIN_DESCRIPTION_CHARS, so without this the "too thin" test would never send
#: those rows to the employer's ATS for the full text and the apply-link
#: check. Keyed on who supplied the *body*, not on ``job.source``, because a
#: merge can copy a preview into a row another source discovered.
PREVIEW_DESCRIPTION_SOURCES = ('freehire_preview',)

#: Upstream boards whose relayed id is ``{board}:{job id}`` and maps onto a
#: fetcher above. Used only when the apply URL itself cannot be identified —
#: an employer career site fronting Greenhouse, say
#: ``careers.formlabs.com/job/8262437/apply/?gh_jid=8262437``.
_UPSTREAM_ID_PATTERNS = {
    'greenhouse': re.compile(r'^(?P<slug>[A-Za-z0-9_.\-]+):(?P<job_id>\d+)$'),
    'lever': re.compile(r'^(?P<slug>[A-Za-z0-9_.\-]+):(?P<job_id>[0-9a-f-]{16,})$'),
    'ashby': re.compile(r'^(?P<slug>[A-Za-z0-9_.\-]+):(?P<job_id>[0-9a-f-]{16,})$'),
}


def is_relayed_preview(job):
    """True for a relayed preview that has not been read from the ATS yet."""
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    return bool(
        get('description_source') in PREVIEW_DESCRIPTION_SOURCES
        and get('description_fetched_at') is None
    )


def needs_enrichment(job):
    """True when the stored description is too thin to score against, or is
    only a relayed preview of the employer's posting."""
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    body = clean_html(get('description') or '').strip()
    return len(body) < Config.MIN_DESCRIPTION_CHARS or is_relayed_preview(job)


def identify_job(job):
    """``(platform, slug, job_id, from_url)`` for a job, else ``None``.

    The apply URL is always tried first. Failing that, a relaying source's
    upstream board reference is used to *read* the posting. ``from_url`` says
    which: only a fetch that went through the stored apply URL's own identity
    may mark that URL verified. Reading the posting by reference proves the
    posting exists, not that the career-site link in front of it resolves —
    that stays for :mod:`services.batch_verify` to check.
    """
    identified = identify(candidate_url(job))
    if identified:
        return identified + (True,)
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    pattern = _UPSTREAM_ID_PATTERNS.get((get('source_upstream') or '').lower())
    match = pattern.match((get('source_upstream_id') or '').strip()) if pattern else None
    if match:
        return (get('source_upstream').lower(), match.group('slug'),
                match.group('job_id'), False)
    return None


def _record_posting_ids(job, payload):
    """Store the employer's requisition number and closing date.

    The requisition fills a gap only. The closing date follows the employer:
    an extended deadline replaces the old one, because that is what the
    posting now says.
    """
    if payload.get('requisition_id') and not getattr(job, 'requisition_id', None):
        job.requisition_id = payload['requisition_id']
    if payload.get('closing_date'):
        job.closing_date = payload['closing_date']


def enrich_job(job, session, now=None, apply_changes=True):
    """Fetch the authoritative posting and fill in what we are missing.

    Returns ``{status, platform, reason, ...}``. Never raises: one unreachable
    board must not stop a run over hundreds of jobs.
    """
    now = now or datetime.now(timezone.utc)
    identified = identify_job(job)
    if not identified:
        return {'status': UNSUPPORTED, 'platform': None,
                'reason': 'No ATS parser for this apply URL'}

    platform, slug, job_id, from_url = identified
    try:
        payload = FETCHERS[platform](session, slug, job_id)
    except Exception as exc:                      # network, TLS, bad JSON
        logger.debug('Enrichment failed for job %s: %s',
                     getattr(job, 'id', '?'), exc)
        message = f'{type(exc).__name__}: {exc}'
        status = FAILED
        if any(f' {code} ' in f' {message} ' or f'{code} Client Error' in message
               for code in BLOCKED_STATUS):
            status = BLOCKED
        return {'status': status, 'platform': platform,
                'reason': message[:160]}

    if not from_url and payload.get('title'):
        # Read by an upstream reference someone else supplied. Make sure it
        # is this posting before taking its text or its date.
        from services.dedupe import normalize_title
        if normalize_title(payload['title']) != normalize_title(
                getattr(job, 'title', '')):
            return {'status': UNSUPPORTED, 'platform': platform,
                    'reason': 'Upstream reference names a different posting'}

    # --- the posting is gone -------------------------------------------
    if payload['closed']:
        if apply_changes:
            # Evidence the listing is dead. `services/lifecycle` turns this
            # into CLOSED; the row itself is kept.
            job.application_url_status = 'dead'
            job.application_url_checked_at = now
            job.last_verified_at = now
            job.verification_status = 'dead'
        return {'status': GONE, 'platform': platform,
                'reason': 'The board is live but no longer lists this posting'}

    if apply_changes:
        _record_posting_ids(job, payload)

    fetched = (payload['description'] or '').strip()
    if not fetched:
        return {'status': EMPTY, 'platform': platform,
                'reason': 'The ATS returned no description text'}

    stored = clean_html(getattr(job, 'description', '') or '').strip()
    preview = is_relayed_preview(job)
    improves = (len(stored) < Config.MIN_DESCRIPTION_CHARS
                or len(fetched) >= len(stored) + MIN_IMPROVEMENT_CHARS
                # A truncated preview loses to any fuller copy of itself.
                or (preview and len(fetched) > len(stored)))
    if not improves:
        if apply_changes:
            if from_url:
                job.application_url_status = 'verified'
                job.application_url_checked_at = now
                job.last_verified_at = now
            if preview:
                # The employer's text was read and is no longer than what we
                # hold; record the attempt so the row is not re-fetched.
                job.description_fetched_at = now
        return {'status': UNCHANGED, 'platform': platform,
                'reason': 'Stored description is already as complete',
                'fetched_chars': len(fetched), 'stored_chars': len(stored)}

    result = {
        'status': ENRICHED, 'platform': platform,
        'stored_chars': len(stored), 'fetched_chars': len(fetched),
        'date_corrected': False, 'reason': 'Description fetched from the ATS',
        'via': 'apply_url' if from_url else 'upstream_reference',
    }

    if apply_changes:
        job.description = fetched
        job.description_partial = False
        job.description_source = platform
        job.description_fetched_at = now
        if from_url:
            # Fetching the page *is* a verification of the apply URL — but
            # only when the page was found through that URL.
            job.application_url_status = 'verified'
            job.application_url_checked_at = now
            job.last_verified_at = now
            job.verification_status = 'verified'

        # The employer's own create-time outranks a feed's guess. Only ever
        # set from a create-time field; `updated_at` never reaches here.
        posted = payload['posted_at']
        if posted is not None and posted <= now:
            if job.date_posted is None or abs(
                    (job.date_posted.replace(tzinfo=timezone.utc)
                     if job.date_posted.tzinfo is None else job.date_posted)
                    - posted).total_seconds() > 86400:
                job.date_posted = posted
                job.date_posted_origin = f'{platform}_first_published'
                result['date_corrected'] = True
        # Fill only genuinely empty fields; never overwrite a real value.
        if payload['location'] and not (job.location or '').strip():
            job.location = payload['location']
    return result


# ---------------------------------------------------------------------------
# Batch
# ---------------------------------------------------------------------------
def enrichable_query(Job, limit=None):
    """Stored jobs whose apply URL points at an ATS we can read.

    Ordered freshest-first so a budgeted run spends its requests on the
    postings the user is most likely to act on.
    """
    query = (Job.query
             .filter(Job.duplicate_of_id.is_(None))
             .filter(Job.application_url.isnot(None)
                     | Job.job_url.isnot(None))
             .order_by(Job.date_posted.desc().nullslast()))
    jobs = [job for job in query.all()
            if needs_enrichment(job) and identify_job(job)]
    return jobs[:limit] if limit else jobs


def enrich_jobs(db_session, Job, jobs=None, limit=None, session=None,
                progress=None, now=None):
    """Enrich a batch. Returns per-outcome counts plus per-platform detail."""
    import requests

    from scrapers.base_scraper import _SSL_VERIFY

    close_session = session is None
    if session is None:
        session = requests.Session()
        session.verify = _SSL_VERIFY
        session.headers.update({'User-Agent': 'Mozilla/5.0 (compatible; '
                                              'JobTracker/2.0)'})

    if jobs is None:
        jobs = enrichable_query(Job, limit=limit)

    stats = {outcome: 0 for outcome in OUTCOMES}
    stats['date_corrected'] = 0
    # Rows whose description (or preview status) changed, so the caller can
    # rescore exactly those; enrichment itself never scores.
    changed_ids = []
    by_platform = {}
    try:
        for index, job in enumerate(jobs, start=1):
            try:
                result = enrich_job(job, session, now=now)
            except Exception as exc:      # belt and braces; must never abort
                logger.warning('Enrichment crashed on job %s: %s',
                               getattr(job, 'id', '?'), exc)
                result = {'status': FAILED, 'platform': None,
                          'reason': str(exc)[:160]}
            stats[result['status']] += 1
            if result['status'] in (ENRICHED, UNCHANGED) and getattr(job, 'id', None):
                changed_ids.append(job.id)
            if result.get('date_corrected'):
                stats['date_corrected'] += 1
            platform = result.get('platform') or 'unknown'
            bucket = by_platform.setdefault(
                platform, {outcome: 0 for outcome in OUTCOMES})
            bucket[result['status']] += 1
            if index % 25 == 0:
                db_session.commit()
                if progress:
                    progress(index, len(jobs))
        db_session.commit()
    finally:
        if close_session:
            session.close()

    stats['attempted'] = len(jobs)
    stats['by_platform'] = by_platform
    stats['changed_ids'] = changed_ids
    logger.info('ENRICHMENT COMPLETE %s',
                {k: v for k, v in stats.items()
                 if k not in ('by_platform', 'changed_ids')})
    return stats
