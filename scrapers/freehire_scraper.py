"""Freehire (https://freehire.me) — public jobs search API.

What it is
----------
Freehire is an open-source (MIT) aggregator that crawls employer ATSs
(Workday, Greenhouse, Lever, Ashby, iCIMS, SmartRecruiters, ...), company
career sites and a number of job boards, and serves them through a keyless
HTTP API: ``GET /api/v1/jobs/search`` (docs: https://freehire.me/docs/api).
No API key is needed, so none is configured, invented or sent.

How it is used here
-------------------
Freehire is a **discovery** source. It finds postings; it is not trusted as
the record of them. Each row keeps the employer's own posting URL (minus
Freehire's ``utm_source`` tag), and the existing employer-board enrichment
(:mod:`services.enrichment`) fetches the full description and verifies the
posting from the employer's ATS afterwards. The search endpoint only returns
a truncated description preview, so every row is stored ``description_partial``.

Request volume
--------------
The docs state that a per-minute rate limit exists but publish no number and
no SLA, so the adapter stays small: one request per discovery term (the
scheduled run passes the seven-family rotation, one term per family), capped
by ``FREEHIRE_MAX_QUERIES``, one page each, with a pause between requests.
It runs only inside the scheduled / "Refresh jobs now" discovery cycle —
never on a page view, which reads the database.

Dates — four different clocks
-----------------------------
* ``created_at`` is when **Freehire** first recorded the listing (it is what
  ``open_within_days`` filters on). That is a third party's first-seen time,
  not a posting date. It is stored as ``source_first_seen_at`` and never
  reaches ``date_posted`` or freshness.
* ``posted_at`` is the date the upstream board states. Freehire's own docs
  warn that some boards "restate that date on every crawl" — a live sample
  showed a Greenhouse posting with ``posted_at`` two days *after* Freehire
  first recorded it. So it becomes ``date_posted`` (origin
  ``freehire_posted``) only when it is consistent: not in the future, not
  later than ``created_at``, and not flagged ``reality.fake_freshness``.
  Otherwise ``date_posted`` stays NULL. Enrichment later replaces it with the
  employer's create-time field when the board exposes one.
* ``updated_at`` / ``last_seen_at`` are never posting dates.

Fields deliberately NOT used as evidence
----------------------------------------
Freehire's ``enrichment`` object (seniority, visa_sponsorship,
experience_years_min, salary, ...) is its own LLM classification of the text, and a
live sample tagged "Data Engineer 4 (Manager, IC)" as ``intern``. The
tracker's own requirement, experience and sponsorship detectors read the
posting text instead. The one exception is an *explicit* non-full-time
``employment_type`` (internship / part_time / contract / fellowship), which is
used only to exclude; an unclassified type stays unknown (NULL), never assumed
full-time.
"""

import logging
import re
import time
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import requests

from .base_scraper import BaseScraper

logger = logging.getLogger(__name__)

BASE_URL = 'https://freehire.me/api/v1'
SEARCH_PATH = '/jobs/search'

#: Freehire ``employment_type`` values that rule a posting out of a full-time
#: search. Sent as ``employment_type_exclude`` rather than asking for
#: ``employment_type=full_time``: the positive filter drops every posting
#: Freehire never classified (about three in four, measured on 2026-10-09),
#: and an unclassified type is not evidence of an internship.
EXCLUDED_EMPLOYMENT_TYPES = ('internship', 'part_time', 'contract', 'fellowship')

#: Upstream ``source`` values whose ``url`` points at another job board, not
#: at the employer. Freehire relays them, but the link is not an employer
#: application URL, the description is a second-hand copy, and several are
#: boards this tracker already queries directly (Adzuna, The Muse, RemoteOK,
#: Remotive, Arbeitnow).
#: Skipped by default and counted, see ``FREEHIRE_INCLUDE_AGGREGATOR_COPIES``.
AGGREGATOR_UPSTREAMS = frozenset({
    'adzuna', 'himalayas', 'whatjobs', '4dayweek', 'jobstash', 'powertofly',
    'remotedotcom', 'seek', 'telegram', 'themuse', 'remoteok', 'remotive',
    'arbeitnow', 'weworkremotely', 'hackernews', 'reed', 'getro', 'eures',
    'aijobs', 'jobicy', 'workingnomads', 'nodesk', 'jobspresso', 'jobleads',
    'jobstreet', 'djinni', 'infojobs', 'jobnet', 'jobdanmark', 'thehub',
    'remotli', 'cryptocurrencyjobs', 'startupandvc', 'workablemarketplace',
    'energyjobline', 'gulftalent', 'nofluffjobs', 'solidjobs', 'getonbrd',
    'geekjob', 'geekhunter', 'habr_career', 'hh', 'vagas', 'enlizt',
    'wellfound', 'workatastartup', 'speedrun',
})

#: HTTP statuses worth one more try. Everything else in 4xx is our request.
RETRYABLE_STATUS = (429, 500, 502, 503, 504)

#: A ``posted_at`` this close to Freehire's own ``created_at`` is Freehire's
#: crawl time, not a source date. Measured on 2026-10-09: rows relayed from
#: Paycom and Zoho Recruit carried ``posted_at == created_at`` to the second,
#: while every genuine source date was at least eight minutes earlier.
CRAWL_TIME_TOLERANCE_SECONDS = 60

#: Freehire's own redirect to a posting, without its ``?src=`` tag. Stored
#: only when the API gives no employer URL, and always labelled a relay; it
#: is never fetched by the link checker (services/verification).
_GO_LINK = re.compile(r'https://freehire\.me/api/v1/go/[a-z0-9\-]+', re.I)


def is_aggregator_upstream(upstream):
    key = (upstream or '').strip().lower()
    if not key:
        return False
    # Freehire suffixes regional WhatJobs feeds: whatjobs-uk, whatjobs-ca, ...
    return key in AGGREGATOR_UPSTREAMS or key.split('-', 1)[0] in AGGREGATOR_UPSTREAMS


def strip_tracking(url):
    """Drop ``utm_*`` parameters Freehire appends; keep everything else.

    Only tracking parameters go. Identifiers that live in the query string
    (Greenhouse's ``gh_jid``) are kept, because some employer career sites
    need them to resolve the posting. Nothing is ever added.
    """
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ('http', 'https') or not parts.netloc:
        return None
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith('utm_')]
    return urlunsplit((parts.scheme, parts.netloc, parts.path,
                       urlencode(query), parts.fragment))


def parse_timestamp(value):
    """ISO-8601 -> aware UTC datetime, else None."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def trusted_posting_date(item, now=None):
    """``(date_posted, origin)`` for a Freehire row — or ``(None, 'unknown')``.

    See the module docstring. A restated or flagged date is dropped, never
    clamped or adjusted: an adjusted date would be one we made up.
    """
    now = now or datetime.now(timezone.utc)
    posted = parse_timestamp(item.get('posted_at'))
    if posted is None:
        return None, 'unknown'
    if posted > now:
        return None, 'unknown'
    reality = item.get('reality') or {}
    if reality.get('fake_freshness') is True:
        return None, 'unknown'
    first_recorded = parse_timestamp(item.get('created_at'))
    if first_recorded is None:
        return None, 'unknown'
    if (first_recorded - posted).total_seconds() < CRAWL_TIME_TOLERANCE_SECONDS:
        # Later than Freehire's first sighting means the board restated it;
        # equal (to within a minute) means Freehire filled in its own crawl
        # time for a board that gave no date. Neither is a posting date.
        return None, 'unknown'
    return posted, 'freehire_posted'


class FreehireScraper(BaseScraper):
    """Keyless search over Freehire's public API, one request per term."""

    def __init__(self, session=None, sleep=None):
        super().__init__()
        self.source_name = 'freehire'
        from config.settings import Config

        self.base_url = getattr(Config, 'FREEHIRE_BASE_URL', BASE_URL).rstrip('/')
        self.timeout = float(getattr(Config, 'FREEHIRE_TIMEOUT', 20))
        self.max_retries = max(0, int(getattr(Config, 'FREEHIRE_MAX_RETRIES', 2)))
        self.backoff = float(getattr(Config, 'FREEHIRE_BACKOFF_SECONDS', 2.0))
        self.max_backoff = float(getattr(Config, 'FREEHIRE_MAX_BACKOFF_SECONDS', 30.0))
        self.request_delay = float(getattr(Config, 'FREEHIRE_REQUEST_DELAY', 1.0))
        self.page_size = max(1, min(100, int(getattr(Config, 'FREEHIRE_PAGE_SIZE', 50))))
        self.max_queries = max(1, int(getattr(Config, 'FREEHIRE_MAX_QUERIES', 8)))
        self.open_within_days = int(getattr(Config, 'FREEHIRE_OPEN_WITHIN_DAYS', 14))
        self.include_aggregators = bool(
            getattr(Config, 'FREEHIRE_INCLUDE_AGGREGATOR_COPIES', False))
        self.default_terms = list(getattr(Config, 'SEARCH_KEYWORDS', [])[:5])
        if session is not None:
            self.session = session
        self.session.headers.update({'Accept': 'application/json'})
        # Injected in tests so retry backoff does not actually wait.
        self._sleep = sleep or time.sleep
        self.reset_counters()

    # -- counters ----------------------------------------------------------
    def reset_counters(self):
        self.requests_made = 0
        self.queries_ok = 0
        self.queries_failed = 0
        self.listings_seen = 0
        self.skipped_non_us = 0
        self.skipped_ambiguous_country = 0
        self.skipped_employment_type = 0
        self.skipped_aggregator = 0
        self.skipped_closed = 0
        self.skipped_malformed = 0
        self.relay_links = 0
        self.dates_rejected = 0
        # Listings already returned by an earlier term this run. Counted so
        # listings_seen reconciles exactly against the per-reason counters.
        self.duplicate_listings = 0
        self.retries = 0
        self.last_error = None

    def health_summary(self):
        return {
            'requests_made': self.requests_made,
            'queries_ok': self.queries_ok,
            'queries_failed': self.queries_failed,
            'listings_seen': self.listings_seen,
            'skipped_non_us': self.skipped_non_us,
            'skipped_ambiguous_country': self.skipped_ambiguous_country,
            'skipped_employment_type': self.skipped_employment_type,
            'skipped_aggregator_copy': self.skipped_aggregator,
            'skipped_closed': self.skipped_closed,
            'skipped_malformed': self.skipped_malformed,
            'stored_with_relay_link': self.relay_links,
            'duplicate_listings': self.duplicate_listings,
            'posting_dates_rejected': self.dates_rejected,
            'retries': self.retries,
            'access': 'public-keyless-api',
        }

    def failure_message(self):
        if self.queries_failed and self.last_error:
            return (f'Freehire: {self.queries_failed} of '
                    f'{self.queries_failed + self.queries_ok} queries failed '
                    f'({self.last_error})')
        if (self.listings_seen and self.skipped_malformed * 2 >= self.listings_seen
                and self.skipped_malformed + self.skipped_aggregator >= self.listings_seen - 1):
            # Measured 2026-11-30: 274 of 308 rows arrived with an empty
            # employer `url` (only a freehire.me redirect), so nothing could
            # be stored without constructing a link. That is a source change
            # to report, not "no listings".
            return (f'Freehire: {self.skipped_malformed} of {self.listings_seen} listings had no '
                    'employer link (the API now returns only its own redirect), so none '
                    'could be stored')
        return None

    # -- HTTP --------------------------------------------------------------
    def _retry_wait(self, attempt, response=None):
        wait = self.backoff * (2 ** attempt)
        if response is not None:
            header = response.headers.get('Retry-After') if response.headers else None
            try:
                wait = max(wait, float(header))
            except (TypeError, ValueError):
                pass
        return min(wait, self.max_backoff)

    def _get_json(self, params):
        """GET the search endpoint with bounded retries.

        Retries only what can heal: timeouts, connection errors, 429 and 5xx.
        A 4xx is our request being wrong and fails immediately. Raises on the
        final failure; the caller decides what that means for the run.
        """
        url = f'{self.base_url}{SEARCH_PATH}'
        last_exc = None
        for attempt in range(self.max_retries + 1):
            response = None
            try:
                self.requests_made += 1
                response = self.safe_get(url, params=params, timeout=self.timeout)
                if response.status_code in RETRYABLE_STATUS:
                    raise requests.HTTPError(
                        f'{response.status_code} from Freehire', response=response)
                response.raise_for_status()
                return response.json()
            except (requests.Timeout, requests.ConnectionError) as exc:
                last_exc = exc
            except requests.HTTPError as exc:
                last_exc = exc
                status = getattr(exc.response, 'status_code', None)
                if status not in RETRYABLE_STATUS:
                    raise
            except ValueError as exc:      # body was not JSON
                raise RuntimeError(f'Freehire returned non-JSON: {exc}') from exc
            if attempt < self.max_retries:
                wait = self._retry_wait(attempt, response)
                self.retries += 1
                logger.warning('Freehire: attempt %s failed (%s); retrying in %.1fs',
                               attempt + 1, last_exc, wait)
                self._sleep(wait)
        raise last_exc

    def build_params(self, term):
        params = [
            ('q', f'"{term}"'),
            # Title only: a description mentioning "data engineer" once is
            # not a data engineering role, and the families are title-led.
            ('q_fields', 'title'),
            ('countries', 'us'),
            ('sort', 'created_at'),
            ('order', 'desc'),
            ('limit', self.page_size),
        ]
        params.extend(('employment_type_exclude', value)
                      for value in EXCLUDED_EMPLOYMENT_TYPES)
        if self.open_within_days > 0:
            # Bounds the request to listings Freehire recorded recently. It is
            # a request filter only — it never feeds a posting date.
            params.append(('open_within_days', self.open_within_days))
        return params

    # -- parsing -----------------------------------------------------------
    def parse_job_listing(self, item, now=None) -> dict:
        """One Freehire job object -> the tracker's job dict, or None."""
        if not isinstance(item, dict):
            self.skipped_malformed += 1
            return None
        from services.location_pref import non_us_evidence, spelled_us_signal
        from services.text_utils import clean_html

        slug = (item.get('public_slug') or '').strip()
        title = (item.get('title') or '').strip()
        url = strip_tracking(item.get('url'))
        relay_link = False
        if not url and _GO_LINK.match(item.get('apply_url') or ''):
            # Since late Nov 2026 the API leaves `url` empty and supplies only
            # its own redirect. That link is stored as given and labelled a
            # relay (RELAY_APPLY_URL_MARKERS): Apply waits on the employer's
            # posting, which enrichment reads by `source_upstream_id` (#38).
            url = _GO_LINK.match(item['apply_url']).group(0)
            relay_link = True
        if not slug or not title or not url:
            # No identity, no title, or no employer link we could store
            # without constructing one.
            self.skipped_malformed += 1
            return None

        if item.get('closed_at'):
            self.skipped_closed += 1
            return None

        upstream = (item.get('source') or '').strip().lower() or None
        if not self.include_aggregators and is_aggregator_upstream(upstream):
            self.skipped_aggregator += 1
            return None

        enrichment = item.get('enrichment') or {}
        employment_type = (enrichment.get('employment_type') or '').lower()
        if employment_type in EXCLUDED_EMPLOYMENT_TYPES:
            self.skipped_employment_type += 1
            return None

        location = (item.get('location') or '').strip()
        countries = [str(c).lower() for c in (item.get('countries') or [])]
        if 'us' not in countries or non_us_evidence(location):
            # Freehire's geography is a hint, not proof (it resolves "MA" to
            # Morocco often enough to show in its own facets), so both must
            # agree before a row is treated as a US posting.
            self.skipped_non_us += 1
            return None
        if len(set(countries)) > 1 and not spelled_us_signal(location):
            # Freehire itself names a second country and the text offers only
            # a two-letter code: "Amsterdam, NH, nl" -> ['nl', 'us']. That is
            # not positive evidence of a US worksite, so it is left out.
            self.skipped_ambiguous_country += 1
            return None

        date_posted, origin = trusted_posting_date(item, now=now)
        if origin == 'unknown' and item.get('posted_at'):
            self.dates_rejected += 1

        work_mode = item.get('work_mode')
        modes = work_mode if isinstance(work_mode, list) else [work_mode]
        is_remote = 'remote' in [str(m).lower() for m in modes if m]

        job = self.create_job_dict(
            title=title,
            company=(item.get('company') or '').strip(),
            location=location,
            description=clean_html(item.get('description') or ''),
            job_url=url,
            date_posted=date_posted,
            date_posted_origin=origin,
            is_remote=is_remote,
            # The Freehire record id — addressable on its API as /jobs/{slug}.
            external_id=slug,
            job_type='full-time' if employment_type == 'full_time' else None,
            source_url=url,
            application_url=url,
            # The search endpoint returns a preview, not the posting.
            description_partial=True,
        )
        # Who supplied the body: a preview, until enrichment reads the
        # employer's posting (services.enrichment.PREVIEW_DESCRIPTION_SOURCES).
        job['description_source'] = 'freehire_preview'
        if relay_link:
            self.relay_links += 1
        # Freehire's own first-recorded time: discovery metadata, never a
        # posting date (see module docstring).
        job['source_first_seen_at'] = parse_timestamp(item.get('created_at'))
        job['source_upstream'] = upstream
        job['source_upstream_id'] = (str(item.get('external_id')).strip()
                                     if item.get('external_id') else None)
        return job

    # -- public entry points -------------------------------------------------
    def search_jobs(self, keyword: str = None, location: str = None, page: int = 1) -> list:
        """One request for one term. Raises when Freehire cannot be reached."""
        term = (keyword or '').strip()
        if not term:
            return []
        payload = self._get_json(self.build_params(term)) or {}
        items = payload.get('data') or []
        self.listings_seen += len(items)
        jobs = []
        for item in items:
            parsed = self.parse_job_listing(item)
            if parsed:
                jobs.append(parsed)
        return jobs

    def scrape(self, keywords: list = None, locations: list = None) -> list:
        """A bounded pass: up to ``max_queries`` terms, one page each.

        One failing term does not stop the others. When **every** term fails
        the last error is raised, so the run records this source as failed —
        an outage must read as an outage, not as "found nothing".
        """
        self.reset_counters()
        terms, seen_terms = [], set()
        for term in (keywords or self.default_terms):
            key = (term or '').strip().lower()
            if key and key not in seen_terms:
                seen_terms.add(key)
                terms.append(term.strip())
        terms = terms[:self.max_queries]

        jobs, seen, last_exc = [], set(), None
        for index, term in enumerate(terms):
            if index:
                self._sleep(self.request_delay)
            try:
                found = self.search_jobs(term)
                self.queries_ok += 1
            except Exception as exc:
                self.queries_failed += 1
                self.last_error = f'{type(exc).__name__}: {exc}'[:160]
                last_exc = exc
                logger.warning('Freehire: query %r failed: %s', term, exc)
                continue
            for job in found:
                if job['external_id'] in seen:
                    self.duplicate_listings += 1
                    continue
                seen.add(job['external_id'])
                jobs.append(job)

        if terms and not self.queries_ok and last_exc is not None:
            raise RuntimeError(f'Freehire unavailable: {self.last_error}') from last_exc

        # Every listing lands in exactly one of these; posting_dates_rejected
        # is not among them because those rows are kept (with a NULL date).
        logger.info(
            'Freehire: %s queries (%s failed, %s retries), %s listings -> %s US '
            'candidates + %s repeated across terms + %s aggregator copies + '
            '%s non-US + %s ambiguous country + %s wrong employment type + '
            '%s closed + %s malformed; %s posting dates dropped',
            len(terms), self.queries_failed, self.retries, self.listings_seen,
            len(jobs), self.duplicate_listings, self.skipped_aggregator,
            self.skipped_non_us, self.skipped_ambiguous_country,
            self.skipped_employment_type, self.skipped_closed,
            self.skipped_malformed, self.dates_rejected,
        )
        return jobs
