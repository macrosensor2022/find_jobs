"""
Adzuna API scraper — free backbone (~1000 calls/month).

Runs US + IN country indexes with a hard per-run call budget
(MAX_ADZUNA_CALLS, default 20). Missing credentials → skip with warning.
"""

from __future__ import annotations

import logging
import time
import urllib.parse
from datetime import datetime, timezone

from config.settings import Config
from scrapers.base_scraper import (
    STOP_STATUSES, BaseScraper, api_failure_reason, provider_message,
)
from services.api_quota import QuotaExhausted, rotated

logger = logging.getLogger(__name__)

# Adzuna's redirect_url carries our ADZUNA_APP_ID as `utm_source`. The link
# works without it, and a credential must not reach the page or the database.
_TRACKING_PARAMS = ('utm_source', 'utm_medium')


def strip_tracking(url: str) -> str:
    if not url:
        return url
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k not in _TRACKING_PARAMS]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


class AdzunaScraper(BaseScraper):
    def __init__(self):
        super().__init__()
        self.source_name = 'adzuna'
        self.app_id = getattr(Config, 'ADZUNA_APP_ID', '') or ''
        self.app_key = getattr(Config, 'ADZUNA_APP_KEY', '') or ''
        self.max_calls = int(getattr(Config, 'MAX_ADZUNA_CALLS', 20))
        self.calls_used = 0
        self.secrets = (self.app_id, self.app_key)
        self.quota_provider = 'adzuna'
        self.reset_counters()
        self.session.headers.update({'Accept': 'application/json'})

    def reset_counters(self):
        self.calls_ok = 0
        self.last_error = None
        # Set when the run must send nothing more: quota exhausted, or a
        # 401/403/429 that a retry inside the same run would only repeat.
        self.stopped = None

    def failure_message(self):
        """Every call failing is a failed source, not an empty one: a rejected
        key or an exhausted quota must not read as "no jobs today"."""
        if not self.calls_ok and (self.stopped or (self.calls_used and self.last_error)):
            return f'Adzuna: {self.stopped or self.last_error}'
        return None

    def _has_credentials(self) -> bool:
        return bool(self.app_id and self.app_key)

    def search_jobs(self, keyword: str = None, location: str = None, page: int = 1) -> list:
        """Single keyword/location/page fetch (counts as one API call)."""
        if not self._has_credentials():
            logger.warning(
                'Adzuna: missing ADZUNA_APP_ID / ADZUNA_APP_KEY — skipping'
            )
            return []

        if self.calls_used >= self.max_calls:
            logger.info(
                f'Adzuna: call budget exhausted ({self.calls_used}/{self.max_calls})'
            )
            return []

        country = 'us'
        # Allow "us:Boston, MA" or plain location; country chosen by scrape()
        market = 'US'
        where = location or ''
        if where.lower().startswith('in:'):
            country, where, market = 'in', where[3:].strip(), 'IN'
        elif where.lower().startswith('us:'):
            country, where, market = 'us', where[3:].strip(), 'US'

        return self._fetch_page(keyword or 'Data Engineer', where, country, market, page)

    def _fetch_page(self, what: str, where: str, country: str, market: str, page: int = 1) -> list:
        if self.calls_used >= self.max_calls:
            return []

        params = {
            'app_id': self.app_id,
            'app_key': self.app_key,
            'results_per_page': 50,
            'what': what,
            'max_days_old': 7,
            'sort_by': 'date',
        }
        if where:
            params['where'] = where

        url = f'https://api.adzuna.com/v1/api/jobs/{country}/search/{page}'
        try:
            time.sleep(0.35)
            resp = self.safe_get(url, params=params, timeout=30)
            self.calls_used += 1
            if resp.status_code != 200:
                self.last_error = api_failure_reason(
                    resp.status_code, 'ADZUNA_APP_ID / ADZUNA_APP_KEY',
                    self.redact(provider_message(resp)))
                logger.warning(f'Adzuna {self.last_error} ({country}/{what}/{where})')
                if resp.status_code in STOP_STATUSES:
                    self.stopped = self.last_error
                    if resp.status_code == 429 and self.quota is not None:
                        self.quota.block_until_reset('Adzuna returned HTTP 429')
                return []
            self.calls_ok += 1
            results = resp.json().get('results') or []
            jobs = []
            for item in results:
                parsed = self.parse_job_listing(item, market=market)
                if parsed:
                    jobs.append(parsed)
            logger.info(
                f"Adzuna [{country}]: {len(jobs)} jobs for '{what}'"
                f"{f' in {where}' if where else ''} "
                f"(calls {self.calls_used}/{self.max_calls})"
            )
            return jobs
        except QuotaExhausted as exc:
            # Nothing was sent, so nothing to count here.
            self.stopped = str(exc)
            logger.info(f'Adzuna: {exc}')
            return []
        except Exception as e:
            self.calls_used += 1
            self.last_error = self.redact(e)[:200]
            logger.warning(f'Adzuna fetch error: {self.last_error}')
            return []

    def search_plan(self, keywords=None):
        """Every (term, location) pair, ordered diagonally so consecutive
        calls change both the term and the location."""
        terms = list(getattr(Config, 'ADZUNA_KEYWORDS', None) or keywords
                     or Config.SEARCH_KEYWORDS[:5])
        locs = ([('us', 'US', loc) for loc in getattr(Config, 'ADZUNA_LOCATIONS_US', ['Remote'])]
                + [('in', 'IN', loc) for loc in getattr(Config, 'ADZUNA_LOCATIONS_IN', [])])
        if not terms or not locs:
            return []
        n_terms, n_locs = len(terms), len(locs)
        plan, seen = [], set()
        for k in range(n_terms * n_locs):
            pair = (k % n_terms, (k // n_terms + k) % n_locs)
            if pair not in seen:
                seen.add(pair)
                plan.append((terms[pair[0]],) + locs[pair[1]])
        # The diagonal covers every pair only when the sizes allow; add the rest.
        plan += [(terms[t],) + locs[l] for t in range(n_terms) for l in range(n_locs)
                 if (t, l) not in seen]
        return plan

    def scrape(self, keywords: list = None, locations: list = None) -> list:
        """One budgeted pass over the rotated search plan. Stops at the run
        cap, an exhausted quota, or the first 401/403/429."""
        if not self._has_credentials():
            logger.warning(
                'Adzuna: missing ADZUNA_APP_ID / ADZUNA_APP_KEY — skipping'
            )
            return []

        self.calls_used = 0
        self.reset_counters()
        plan = self.search_plan(keywords)
        start = self.quota.cursor() if self.quota is not None else 0

        all_jobs = []
        seen = set()
        attempted = 0
        for what, country, market, loc in rotated(plan, start):
            if self.calls_used >= self.max_calls or self.stopped:
                break
            attempted += 1
            batch = self._fetch_page(what, loc, country, market, page=1)
            for j in batch:
                key = (j.get('external_id') or j.get('job_url') or '').strip()
                if key and key in seen:
                    continue
                if key:
                    seen.add(key)
                all_jobs.append(j)
        if self.quota is not None and self.calls_used:
            # A search that was sent is spent, even if it failed.
            self.quota.advance(self.calls_used)

        logger.info(
            f'Adzuna scrape done: {len(all_jobs)} jobs, '
            f'calls_used={self.calls_used}/{self.max_calls}'
        )
        return all_jobs

    def parse_job_listing(self, job_data: dict, market: str = 'US') -> dict:
        if not isinstance(job_data, dict):
            return None

        title = job_data.get('title') or ''
        if not title:
            return None

        company_data = job_data.get('company') or {}
        company = (
            company_data.get('display_name', '')
            if isinstance(company_data, dict) else str(company_data or '')
        )

        location_data = job_data.get('location') or {}
        location = ''
        if isinstance(location_data, dict):
            display = location_data.get('display_name') or ''
            area = location_data.get('area') or []
            if area and isinstance(area, list):
                # Prefer display_name; fall back to last 2 area parts
                location = display or ', '.join(str(a) for a in area[-2:])
            else:
                location = display

        job_url = strip_tracking(job_data.get('redirect_url') or '')
        description = job_data.get('description') or ''
        # Adzuna returns truncated snippets — always flag partial
        description_partial = True
        if description and not description.rstrip().endswith('…'):
            # Still a snippet API field even when not ellipsized
            description_partial = True

        date_posted = None
        created = job_data.get('created')
        if created:
            try:
                date_posted = datetime.fromisoformat(str(created).replace('Z', '+00:00'))
            except (ValueError, TypeError):
                date_posted = None

        salary_predicted = bool(job_data.get('salary_is_predicted'))
        # Coerce "0"/"1" string flags some Adzuna payloads use
        if isinstance(job_data.get('salary_is_predicted'), str):
            salary_predicted = job_data.get('salary_is_predicted') in ('1', 'true', 'True')

        salary_min = job_data.get('salary_min')
        salary_max = job_data.get('salary_max')
        try:
            salary_min = int(salary_min) if salary_min is not None else None
            salary_max = int(salary_max) if salary_max is not None else None
        except (TypeError, ValueError):
            salary_min = salary_max = None

        # Do not treat predicted salary as real for ranking — still store but flag
        loc_l = (location or '').lower()
        title_l = title.lower()

        return self.create_job_dict(
            title=title,
            company=company or 'Unknown',
            location=location or '',
            description=description,
            job_url=job_url,
            salary_min=salary_min,
            salary_max=salary_max,
            date_posted=date_posted,
            is_remote='remote' in title_l or 'remote' in loc_l,
            external_id=f"adzuna-{market.lower()}-{job_data.get('id', '')}",
            market=market,
            salary_predicted=salary_predicted,
            description_partial=description_partial,
        )
