"""
ATS-direct job board fetchers (Greenhouse, Lever, Ashby).

Public JSON APIs — no LinkedIn pressure. Boards configured in Config.ATS_BOARDS.
"""

from __future__ import annotations

import logging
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
            resp = self.safe_get(url, timeout=30)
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
            posted = None
            if item.get('updated_at'):
                try:
                    posted = datetime.fromisoformat(
                        item['updated_at'].replace('Z', '+00:00')
                    )
                except (ValueError, TypeError):
                    posted = None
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
            resp = self.safe_get(url, timeout=30)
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
            resp = self.safe_get(url, timeout=30)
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


class AtsBoardScraper(_BoardDiagnostics, BaseScraper):
    """Fan-out scraper that hits all Config.ATS_BOARDS."""

    def __init__(self):
        super().__init__()
        self.source_name = 'ats'
        self._gh = GreenhouseScraper()
        self._lever = LeverScraper()
        self._ashby = AshbyScraper()
        self.board_diagnostics = []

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

    def search_jobs(self, keyword: str = None, location: str = None, page: int = 1) -> list:
        from config.settings import Config
        boards = getattr(Config, 'ATS_BOARDS', []) or []
        all_jobs: List[dict] = []
        seen = set()
        # Diagnostics are per-run, so a board fixed between runs stops being
        # reported as broken.
        self._gh._reset_diagnostics()
        self._lever._reset_diagnostics()
        self._ashby._reset_diagnostics()
        for board in boards:
            platform = (board.get('platform') or '').lower()
            slug = board.get('slug')
            if not slug:
                continue
            if platform == 'greenhouse':
                jobs = self._gh.fetch_board(slug)
            elif platform == 'lever':
                jobs = self._lever.fetch_board(slug)
            elif platform == 'ashby':
                jobs = self._ashby.fetch_board(slug)
            else:
                continue
            for j in jobs:
                eid = j.get('external_id')
                if eid and eid in seen:
                    continue
                if eid:
                    seen.add(eid)
                # Prefer configured hint when location empty
                if not j.get('location') and board.get('hint'):
                    j['location'] = board['hint']
                all_jobs.append(j)
        self.board_diagnostics = (
            self._gh.board_diagnostics
            + self._lever.board_diagnostics
            + self._ashby.board_diagnostics
        )
        return all_jobs

    def scrape(self, keywords: list = None, locations: list = None) -> list:
        return self.search_jobs()

    def parse_job_listing(self, listing) -> dict:
        return listing if isinstance(listing, dict) else {}
