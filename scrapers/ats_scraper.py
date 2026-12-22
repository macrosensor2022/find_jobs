"""
ATS-direct job board fetchers (Greenhouse, Lever, Ashby, Workday).

Public JSON APIs — no LinkedIn pressure. Boards configured in Config.ATS_BOARDS
and Config.WORKDAY_BOARDS.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional

from scrapers.base_scraper import BaseScraper

logger = logging.getLogger(__name__)

def _title_relevant(title: str) -> bool:
    """Keep titles the role classifier can place in a target tier.

    Using the classifier instead of a short keyword list means a real role
    like "Data Quality Analyst" is no longer silently discarded.
    """
    from services.role_classifier import classify_role

    role = classify_role(title or '')
    if role['avoid']:
        return False
    if role['tier'] is not None:
        return True
    return role['family'] == 'data_adjacent'


def _parse_iso(value) -> Optional[datetime]:
    """An ISO-8601 timestamp or date from a feed, or None. Never guessed."""
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
    except (ValueError, TypeError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _clean_req(value) -> Optional[str]:
    """The employer's requisition number as published, trimmed; None if blank."""
    text = str(value).strip() if value is not None else ''
    return text[:64] or None


def _company_name(slug: str) -> str:
    """Resolve the employer's display name for a board slug.

    The slug identifies the real employer, so this is a normalization, not an
    invention. Configured display names win over the de-slugified form.
    """
    from config.settings import Config

    for board in getattr(Config, 'ATS_BOARDS', []) or []:
        if board.get('slug') == slug and board.get('company'):
            return board['company']
    return (slug or '').replace('-', ' ').title()


_TRANSIENT_STATUS = (429, 500, 502, 503, 504)


def _with_retries(call):
    """``call()`` with a bounded retry on what says nothing about the board:
    a timeout, a dropped connection, a 429 or a 5xx. A 404 is an answer and
    is returned at once. The last response (or exception) is what is seen."""
    import requests
    from config.settings import Config

    retries = max(0, int(getattr(Config, 'ATS_FETCH_RETRIES', 1)))
    backoff = float(getattr(Config, 'ATS_RETRY_BACKOFF_SECONDS', 2.0))
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(backoff * attempt)
        try:
            resp = call()
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError):
            if attempt == retries:
                raise
            continue
        if resp.status_code in _TRANSIENT_STATUS and attempt < retries:
            continue
        return resp


class DetailBudget:
    """The run-wide Workday detail-read budget, shared safely across the
    worker threads that read different tenants at the same time."""

    def __init__(self, remaining):
        import threading
        self.remaining = int(remaining)
        self._lock = threading.Lock()

    def take(self):
        with self._lock:
            if self.remaining <= 0:
                return False
            self.remaining -= 1
            return True


class _BoardDiagnostics:
    """Records the outcome of every individual board fetch.

    A board whose slug has died returns HTTP 404 and contributes zero jobs.
    Without this, that zero disappears inside a source that reports `success`,
    so a dead employer board is indistinguishable from an employer with no
    open roles. Five of the sixteen configured slugs were dead and unnoticed
    for exactly this reason.
    """

    def _reset_diagnostics(self):
        self.board_diagnostics = []

    def _record_board(self, platform, slug, http_status=None, jobs=0, error=None):
        if not hasattr(self, 'board_diagnostics'):
            self.board_diagnostics = []
        self.board_diagnostics.append({
            'platform': platform,
            'slug': slug,
            'http_status': http_status,
            'jobs': jobs,
            'error': error,
            'ok': error is None and http_status == 200,
        })


class GreenhouseScraper(_BoardDiagnostics, BaseScraper):
    def __init__(self, board_slug: str = None):
        super().__init__()
        self.source_name = 'greenhouse'
        self.board_slug = board_slug

    def search_jobs(self, keyword: str = None, location: str = None, page: int = 1) -> list:
        # Used via AtsBoardScraper; single-board fetch if slug set
        if not self.board_slug:
            return []
        return self.fetch_board(self.board_slug)

    def fetch_board(self, slug: str) -> List[dict]:
        url = f'https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true'
        try:
            resp = _with_retries(lambda: self.safe_get(url, timeout=30))
            if resp.status_code != 200:
                logger.warning(f"Greenhouse {slug}: HTTP {resp.status_code}")
                self._record_board('greenhouse', slug, http_status=resp.status_code,
                                   error=f'HTTP {resp.status_code}')
                return []
            data = resp.json()
        except Exception as e:
            logger.warning(f"Greenhouse {slug}: {e}")
            self._record_board('greenhouse', slug, error=str(e)[:200])
            return []

        jobs = []
        for item in data.get('jobs') or []:
            title = item.get('title') or ''
            if not _title_relevant(title):
                continue
            loc = ''
            locs = item.get('location') or {}
            if isinstance(locs, dict):
                loc = locs.get('name') or ''
            elif isinstance(locs, str):
                loc = locs
            offices = item.get('offices') or []
            if not loc and offices:
                loc = offices[0].get('name') or ''
            # `first_published` is the create-time field (AGENTS.md #24).
            # `updated_at` used to be stored as the posting date, and an
            # employer re-saving its board made every role on it look posted
            # that day: Twilio roles first seen in August read as posted
            # 2026-10-27. It is the source's update time and nothing more.
            posted = _parse_iso(item.get('first_published'))
            url = item.get('absolute_url') or ''
            jobs.append({
                'title': title,
                'company': _company_name(slug),
                'location': loc,
                'description': item.get('content') or '',
                'job_url': url,
                'source_url': url,
                'application_url': url or None,
                'application_url_status': 'unverified' if url else 'unknown',
                'external_id': f"gh-{slug}-{item.get('id')}",
                'date_posted': posted,
                'date_posted_origin': 'feed' if posted else 'unknown',
                'source_updated_at': _parse_iso(item.get('updated_at')),
                'requisition_id': _clean_req(item.get('requisition_id')),
                'closing_date': _parse_iso(item.get('application_deadline')),
                'is_remote': 'remote' in (loc or '').lower(),
                'job_type': 'full-time',
                'source': 'greenhouse',
            })
        logger.info(f"Greenhouse {slug}: {len(jobs)} relevant jobs")
        self._record_board('greenhouse', slug, http_status=200, jobs=len(jobs))
        return jobs

    def parse_job_listing(self, listing) -> dict:
        return listing if isinstance(listing, dict) else {}


class LeverScraper(_BoardDiagnostics, BaseScraper):
    def __init__(self, board_slug: str = None):
        super().__init__()
        self.source_name = 'lever'
        self.board_slug = board_slug

    def search_jobs(self, keyword: str = None, location: str = None, page: int = 1) -> list:
        if not self.board_slug:
            return []
        return self.fetch_board(self.board_slug)

    def fetch_board(self, slug: str) -> List[dict]:
        url = f'https://api.lever.co/v0/postings/{slug}?mode=json'
        try:
            resp = _with_retries(lambda: self.safe_get(url, timeout=30))
            if resp.status_code != 200:
                logger.warning(f"Lever {slug}: HTTP {resp.status_code}")
                self._record_board('lever', slug, http_status=resp.status_code,
                                   error=f'HTTP {resp.status_code}')
                return []
            data = resp.json()
            if not isinstance(data, list):
                data = data.get('data') or []
        except Exception as e:
            logger.warning(f"Lever {slug}: {e}")
            self._record_board('lever', slug, error=str(e)[:200])
            return []

        jobs = []
        for item in data:
            title = item.get('text') or item.get('title') or ''
            if not _title_relevant(title):
                continue
            cats = item.get('categories') or {}
            loc = cats.get('location') or item.get('location') or 'Remote'
            if isinstance(loc, list):
                loc = ', '.join(loc)
            posted = None
            created = item.get('createdAt')
            if created:
                try:
                    # Lever uses ms epoch
                    ts = int(created) / 1000.0 if int(created) > 1e12 else int(created)
                    posted = datetime.fromtimestamp(ts, tz=timezone.utc)
                except (ValueError, TypeError, OSError):
                    posted = None
            url = item.get('hostedUrl') or item.get('applyUrl') or ''
            jobs.append({
                'title': title,
                'company': _company_name(slug),
                'location': loc,
                'description': item.get('descriptionPlain') or item.get('description') or '',
                'job_url': url,
                'source_url': url,
                'application_url': item.get('applyUrl') or url or None,
                'application_url_status': 'unverified' if url else 'unknown',
                'external_id': f"lever-{slug}-{item.get('id')}",
                'date_posted': posted,
                'date_posted_origin': 'feed' if posted else 'unknown',
                'is_remote': 'remote' in (loc or '').lower(),
                'job_type': 'full-time',
                'source': 'lever',
            })
        logger.info(f"Lever {slug}: {len(jobs)} relevant jobs")
        self._record_board('lever', slug, http_status=200, jobs=len(jobs))
        return jobs

    def parse_job_listing(self, listing) -> dict:
        return listing if isinstance(listing, dict) else {}


class AshbyScraper(_BoardDiagnostics, BaseScraper):
    def __init__(self, board_slug: str = None):
        super().__init__()
        self.source_name = 'ashby'
        self.board_slug = board_slug

    def search_jobs(self, keyword: str = None, location: str = None, page: int = 1) -> list:
        if not self.board_slug:
            return []
        return self.fetch_board(self.board_slug)

    def fetch_board(self, slug: str) -> List[dict]:
        url = f'https://api.ashbyhq.com/posting-api/job-board/{slug}'
        try:
            resp = _with_retries(lambda: self.safe_get(url, timeout=30))
            if resp.status_code != 200:
                logger.warning(f"Ashby {slug}: HTTP {resp.status_code}")
                self._record_board('ashby', slug, http_status=resp.status_code,
                                   error=f'HTTP {resp.status_code}')
                return []
            data = resp.json()
        except Exception as e:
            logger.warning(f"Ashby {slug}: {e}")
            self._record_board('ashby', slug, error=str(e)[:200])
            return []

        jobs = []
        for item in data.get('jobs') or []:
            title = item.get('title') or ''
            if not _title_relevant(title):
                continue
            loc = item.get('location') or ''
            if not loc and item.get('address'):
                addr = item['address']
                if isinstance(addr, dict):
                    loc = ', '.join(filter(None, [
                        addr.get('postalAddress'), addr.get('addressLocality'),
                        addr.get('addressRegion'),
                    ]))
            posted = None
            if item.get('publishedAt'):
                try:
                    posted = datetime.fromisoformat(
                        str(item['publishedAt']).replace('Z', '+00:00')
                    )
                except (ValueError, TypeError):
                    posted = None
            url = item.get('jobUrl') or item.get('applyUrl') or ''
            jobs.append({
                'title': title,
                'company': _company_name(slug),
                'location': loc,
                'description': item.get('descriptionPlain') or item.get('descriptionHtml') or '',
                'job_url': url,
                'source_url': url,
                'application_url': item.get('applyUrl') or url or None,
                'application_url_status': 'unverified' if url else 'unknown',
                'external_id': f"ashby-{slug}-{item.get('id')}",
                'date_posted': posted,
                'date_posted_origin': 'feed' if posted else 'unknown',
                'is_remote': bool(item.get('isRemote')) or 'remote' in (loc or '').lower(),
                'job_type': 'full-time',
                'source': 'ashby',
            })
        logger.info(f"Ashby {slug}: {len(jobs)} relevant jobs")
        self._record_board('ashby', slug, http_status=200, jobs=len(jobs))
        return jobs

    def parse_job_listing(self, listing) -> dict:
        return listing if isinstance(listing, dict) else {}


#: Yielded by ``AtsBoardScraper.iter_board_batches`` once every fast employer
#: board (Greenhouse / Lever / Ashby) has finished, while Workday tenants may
#: still be running. Lets the caller release relays held behind the employer
#: boards without waiting on the slowest tenant.
FAST_BOARDS_DONE = '__fast_boards_done__'


def _workday_known_urls():
    """``{(host, '/site/job/...'): stored URL}`` for Workday postings already
    stored, so a rediscovered posting needs no detail read and its URL is the
    one we already hold. Empty outside an app context (tests, CLI dry runs)."""
    from urllib.parse import urlsplit
    try:
        from backend.models import Job
        rows = (Job.query
                .with_entities(Job.application_url, Job.job_url)
                .filter(Job.job_url.ilike('%myworkdayjobs.com%')
                        | Job.application_url.ilike('%myworkdayjobs.com%'))
                .all())
    except Exception:                       # no app context / no table
        return {}
    known = {}
    for application_url, job_url in rows:
        for url in (application_url, job_url):
            if not url:
                continue
            parts = urlsplit(url)
            path = re.sub(r'^/[a-z]{2}-[A-Z]{2}(?=/)', '', parts.path or '')
            known.setdefault(((parts.netloc or '').lower(), path.lower()), url)
    return known


def _budget_order(postings):
    """Search hits ordered so the detail budget goes to the best-fitting
    titles first: tier 1 (data / database / BI) before tier 2."""
    from services.role_classifier import classify_role

    def tier(item):
        return classify_role(item[1].get('title') or '')['tier'] or 9
    return sorted(postings.items(), key=tier)


def _workday_skip_before_detail(item):
    """True when the search hit alone rules the posting out.

    Only on positive evidence: a ``locationsText`` naming a non-US country,
    or a title carrying a seniority marker the profile rejects. A vague
    "2 Locations" is not evidence and is read.
    """
    from config import careers
    from services.location_pref import non_us_evidence
    from services.text_utils import word_present

    if non_us_evidence(item.get('locationsText') or ''):
        return True
    title = (item.get('title') or '').lower()
    return any(word_present(marker, title) for marker in careers.SENIORITY_REJECT)


class WorkdayScraper(_BoardDiagnostics, BaseScraper):
    """Workday employer career sites, via the public CXS JSON the site calls.

    The search response only carries a *relative* "Posted 3 Days Ago", which
    is never turned into a date (AGENTS.md #24). A posting therefore becomes a
    job only once its detail record has been read: that record has the real
    ``startDate``, the requisition number, the employer's own ``externalUrl``
    (so no URL is ever built from parts) and the full description. Detail
    reads are budgeted; a posting already stored is re-emitted under its
    stored URL without one, which only moves ``last_seen``.
    """

    def __init__(self, known_urls=None):
        super().__init__()
        self.source_name = 'workday'
        self._known_override = known_urls
        self.reset_counters()

    def reset_counters(self):
        self._reset_diagnostics()
        self.details_read = 0
        self.rediscovered = 0
        self.skipped_budget = 0
        self.skipped_non_us = 0
        self.skipped_prefilter = 0

    def search_jobs(self, keyword: str = None, location: str = None, page: int = 1) -> list:
        return []

    def _pause(self):
        from config.settings import Config
        pause = Config.WORKDAY_REQUEST_PAUSE_SECONDS
        if pause > 0:
            time.sleep(pause)

    def fetch_boards(self, boards) -> List[dict]:
        from config.settings import Config
        known = (self._known_override if self._known_override is not None
                 else _workday_known_urls())
        budget = DetailBudget(Config.WORKDAY_DETAIL_BUDGET)
        jobs = []
        for board in boards:
            found, _ = self.fetch_board(board, known, budget)
            jobs.extend(found)
        return jobs

    def fetch_board(self, board, known, budget):
        """``(jobs, detail_reads_used)`` for one career site. ``budget`` is
        the run's remaining detail reads: a number, or a shared
        ``DetailBudget`` when several tenants are read concurrently."""
        from config.settings import Config
        if not isinstance(budget, DetailBudget):
            budget = DetailBudget(budget)
        host = (board.get('host') or '').lower()
        site = board.get('site') or ''
        tenant = host.split('.')[0]
        label = f'{tenant}/{site}'
        search_url = f'https://{host}/wday/cxs/{tenant}/{site}/jobs'
        postings, status, error = {}, None, None
        for term in Config.WORKDAY_SEARCH_TERMS:
            try:
                resp = _with_retries(lambda: self.session.post(
                    search_url, timeout=30, headers={'Accept': 'application/json'},
                    json={'appliedFacets': {}, 'limit': Config.WORKDAY_PAGE_SIZE,
                          'offset': 0, 'searchText': term}))
            except Exception as exc:
                error = str(exc)[:200]
                break
            status = resp.status_code
            if status != 200:
                error = f'HTTP {status}'
                break
            for item in (resp.json() or {}).get('jobPostings') or []:
                path = item.get('externalPath')
                if path and _title_relevant(item.get('title') or ''):
                    postings.setdefault(path, item)
            self._pause()
        if error and not postings:
            logger.warning('Workday %s: %s', label, error)
            self._record_board('workday', label, http_status=status, error=error)
            return [], 0

        jobs, used = [], 0
        for path, item in _budget_order(postings):
            stored = known.get((host, f'/{site}{path}'.lower()))
            if stored:
                self.rediscovered += 1
                jobs.append(self._rediscovery(board, tenant, path, item, stored))
                continue
            if _workday_skip_before_detail(item):
                # A worksite the search result already names as non-US, or a
                # title at a level the profile rules out: not worth a read.
                self.skipped_prefilter += 1
                continue
            if used >= Config.WORKDAY_DETAIL_BUDGET_PER_BOARD or not budget.take():
                self.skipped_budget += 1
                continue
            used += 1
            job = self._read_detail(board, host, tenant, site, path)
            if job:
                jobs.append(job)
            self._pause()
        logger.info('Workday %s: %d relevant postings, %d returned', label, len(postings), len(jobs))
        self._record_board('workday', label, http_status=200, jobs=len(jobs))
        return jobs, used

    def _rediscovery(self, board, tenant, path, item, stored_url):
        return {
            'title': item.get('title') or '',
            'company': board.get('company') or tenant,
            'location': item.get('locationsText') or '',
            'description': '',
            'job_url': stored_url,
            'source_url': stored_url,
            'application_url': stored_url,
            'external_id': f'wd-{tenant}-{path}'[:255],
            'source': 'workday',
        }

    def _read_detail(self, board, host, tenant, site, path):
        try:
            resp = _with_retries(lambda: self.session.get(
                f'https://{host}/wday/cxs/{tenant}/{site}{path}',
                timeout=30, headers={'Accept': 'application/json'}))
        except Exception as exc:
            logger.debug('Workday detail %s%s: %s', host, path, exc)
            return None
        if resp.status_code != 200:
            return None
        self.details_read += 1
        info = (resp.json() or {}).get('jobPostingInfo') or {}
        url = info.get('externalUrl')
        if not url or not info.get('title'):
            return None
        country = ((info.get('country') or {}).get('descriptor') or '').strip()
        if country and country not in ('United States of America', 'United States'):
            self.skipped_non_us += 1
            return None
        posted = _parse_iso(info.get('startDate'))
        if posted and posted > datetime.now(timezone.utc):
            posted = None                     # future-dated: never trusted
        location = info.get('location') or ''
        extra = [loc for loc in info.get('additionalLocations') or [] if loc]
        if extra:
            location = '; '.join([location] + extra) if location else '; '.join(extra)
        arrangement = (info.get('remoteType') or '').strip()
        if arrangement.lower() in ('remote', 'hybrid'):
            location = f'{location} ({arrangement})' if location else arrangement
        time_type = (info.get('timeType') or '').lower()
        job_type = ('full-time' if 'full' in time_type
                    else 'part-time' if 'part' in time_type else None)
        return {
            'title': info['title'],
            'company': board.get('company') or tenant,
            'location': location,
            'description': info.get('jobDescription') or '',
            'description_source': 'workday',
            'description_partial': False,
            'job_url': url,
            'source_url': url,
            'application_url': url,
            'application_url_status': 'unverified',
            'external_id': f'wd-{tenant}-{path}'[:255],
            'date_posted': posted,
            'date_posted_origin': 'workday_first_published' if posted else 'unknown',
            'requisition_id': _clean_req(info.get('jobReqId')),
            'closing_date': _parse_iso(info.get('endDate')),
            'is_remote': arrangement.lower() == 'remote',
            'job_type': job_type,
            'source': 'workday',
        }

    def parse_job_listing(self, listing) -> dict:
        return listing if isinstance(listing, dict) else {}


class AtsBoardScraper(_BoardDiagnostics, BaseScraper):
    """Fan-out scraper that hits all Config.ATS_BOARDS and WORKDAY_BOARDS."""

    def __init__(self):
        super().__init__()
        self.source_name = 'ats'
        self.board_diagnostics = []
        self.workday_counters = {}
        self._prepared_known = None
        self._board_rank = {}

    def prepare(self, known_urls=None, board_rank=None):
        """Hand over what a run needs from the database before the fetch runs
        in a worker thread, which has no app context. Without this the
        Workday known-URL map silently came back empty in the threaded run,
        and every rediscovered Workday posting spent a detail read.

        ``board_rank`` orders boards so the ones that have produced eligible
        target matches before are read first (``{board_key: score}``)."""
        self._prepared_known = known_urls
        self._board_rank = dict(board_rank or {})

    @staticmethod
    def board_key(board):
        platform = (board.get('platform') or 'workday').lower()
        if board.get('host'):
            return f"workday/{board['host'].split('.')[0].lower()}"
        return f"{platform}/{(board.get('slug') or '').lower()}"

    def health_summary(self):
        """Per-board health for this run, for the Scraper / Insights pages.

        Returns counts plus the specific boards that failed, so "the ATS source
        found little" can always be traced to which employer board broke.
        """
        diags = list(self.board_diagnostics or [])
        failed = [d for d in diags if not d['ok']]
        empty = [d for d in diags if d['ok'] and not d['jobs']]
        return {
            'boards_total': len(diags),
            'boards_ok': len(diags) - len(failed),
            'boards_failed': len(failed),
            'boards_empty': len(empty),
            'failures': failed,
            'empty': empty,
        }

    def failure_message(self):
        """One-line explanation of unreachable boards, or None."""
        summary = self.health_summary()
        if not summary['failures']:
            return None
        names = ', '.join(
            f"{d['platform']}/{d['slug']} ({d['error']})"
            for d in summary['failures'][:5]
        )
        extra = '' if len(summary['failures']) <= 5 else f" +{len(summary['failures']) - 5} more"
        return (
            f"{summary['boards_failed']} of {summary['boards_total']} "
            f"employer boards unreachable: {names}{extra}"
        )

    _BOARD_SCRAPERS = {'greenhouse': GreenhouseScraper, 'lever': LeverScraper,
                       'ashby': AshbyScraper}
    _WORKDAY_COUNTERS = ('details_read', 'rediscovered', 'skipped_budget',
                         'skipped_non_us', 'skipped_prefilter')

    def search_jobs(self, keyword: str = None, location: str = None, page: int = 1) -> list:
        return [job for _, jobs in self.iter_board_batches() for job in jobs]

    def iter_board_batches(self):
        """Yield ``(board_label, jobs)`` as each employer board finishes.

        The 111 boards used to be read one after another, and nothing reached
        the database until the last one returned: ~19 minutes, nearly all of
        it the Workday tenants (ten searches plus detail reads each, paced).
        Boards are independent hosts, so they are read concurrently with a
        bounded pool, and each board's jobs are handed back as soon as it
        finishes so the caller can store them while the rest are in flight.

        Politeness is per host and unchanged: one Workday tenant is read by a
        single worker, serially, with its pause between requests. Every task
        gets its own scraper (and HTTP session), so nothing is shared across
        threads except the lock-protected Workday detail budget. The
        "already stored" Workday URL map is read here, on the caller's
        thread, because it needs the app context.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed
        from config.settings import Config

        self.board_diagnostics = []
        self.workday_counters = dict.fromkeys(self._WORKDAY_COUNTERS, 0)
        known = (self._prepared_known if self._prepared_known is not None
                 else _workday_known_urls())
        budget = DetailBudget(Config.WORKDAY_DETAIL_BUDGET)
        seen = set()

        def board_task(board):
            platform = (board.get('platform') or '').lower()
            scraper = self._BOARD_SCRAPERS[platform]()
            scraper._reset_diagnostics()
            jobs = scraper.fetch_board(board['slug'])
            for job in jobs:
                # Prefer configured hint when location empty
                if not job.get('location') and board.get('hint'):
                    job['location'] = board['hint']
            return f"{platform}/{board['slug']}", jobs, scraper.board_diagnostics, {}

        def workday_task(board):
            scraper = WorkdayScraper(known_urls=known)
            jobs, _ = scraper.fetch_board(board, known, budget)
            counters = {k: getattr(scraper, k) for k in self._WORKDAY_COUNTERS}
            label = f"workday/{(board.get('host') or '').split('.')[0]}"
            return label, jobs, scraper.board_diagnostics, counters

        boards = [b for b in (getattr(Config, 'ATS_BOARDS', []) or [])
                  if b.get('slug') and (b.get('platform') or '').lower() in self._BOARD_SCRAPERS]
        workday = list(getattr(Config, 'WORKDAY_BOARDS', []) or [])
        # Boards that have produced eligible matches before are read first;
        # a stable sort keeps the configured order among equals.
        rank = self._board_rank or {}
        boards.sort(key=lambda b: -rank.get(self.board_key(b), 0))
        workday.sort(key=lambda b: -rank.get(self.board_key(b), 0))
        board_pool = ThreadPoolExecutor(
            max_workers=max(1, Config.ATS_FETCH_CONCURRENCY), thread_name_prefix='ats')
        tenant_pool = ThreadPoolExecutor(
            max_workers=max(1, Config.WORKDAY_TENANT_CONCURRENCY), thread_name_prefix='workday')
        try:
            fast = [board_pool.submit(board_task, b) for b in boards]
            futures = fast + [tenant_pool.submit(workday_task, b) for b in workday]
            fast_pending = set(fast)
            if not fast_pending:
                yield FAST_BOARDS_DONE, []
            for future in as_completed(futures):
                if future in fast_pending:
                    fast_pending.discard(future)
                    announce_fast = not fast_pending
                else:
                    announce_fast = False
                try:
                    label, jobs, diagnostics, counters = future.result()
                except Exception as exc:          # a board must never sink the run
                    logger.warning('ATS board task failed: %s', exc)
                    if announce_fast:
                        yield FAST_BOARDS_DONE, []
                    continue
                self.board_diagnostics.extend(diagnostics)
                for key, value in counters.items():
                    self.workday_counters[key] += value
                fresh = []
                for job in jobs:
                    eid = job.get('external_id')
                    if eid and eid in seen:
                        continue
                    if eid:
                        seen.add(eid)
                    fresh.append(job)
                yield label, fresh
                if announce_fast:
                    yield FAST_BOARDS_DONE, []
        finally:
            board_pool.shutdown(wait=False, cancel_futures=True)
            tenant_pool.shutdown(wait=False, cancel_futures=True)

    def scrape(self, keywords: list = None, locations: list = None) -> list:
        return self.search_jobs()

    def parse_job_listing(self, listing) -> dict:
        return listing if isinstance(listing, dict) else {}
