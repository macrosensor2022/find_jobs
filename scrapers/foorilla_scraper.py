"""Foorilla (https://foorilla.com) — public hiring pages.

Why the public pages and not the API
------------------------------------
Foorilla documents a REST API at ``/api/v1/`` (see ``/api/llms.txt``). Every
endpoint except the root returns ``401 {"detail":"Unauthorized"}`` without an
``Api-Key``, and issuing a key requires an active **paid PRO+ subscription**.
The structured CSV/JSON export at ``/hiring/jobs/latest/export/`` is gated the
same way — it 302s to ``/account/`` with the message "Subscribe to PRO to
access this feature."

No credentials were supplied for this project, so the adapter falls back one
rung to the *stable public hiring pages*, which ``robots.txt`` explicitly
allows. Only two hiring paths are disallowed and this module touches neither::

    Disallow: /hiring/companies/
    Disallow: /hiring/jobs/*/apply/

Documented limitations of anonymous access
------------------------------------------
1. **Company is redacted.** Anonymous visitors see ``@ E...`` — the first
   letter only. There is no other copy of the employer name on the page, so
   every Foorilla job is stored with the company *unknown*. It is never
   guessed from the URL slug.
2. **Depth is capped at 1 page (50 listings).** Page 2 returns
   "Continue browsing with PRO" (since 2026-12; page 3 before that). At
   Foorilla's intake that is roughly the last four to five hours, so a
   seven-hour refresh cycle can miss listings in between.
3. **The list age is Foorilla's own discovery time**, not the employer's
   posting date. The list says "3h ago" and the detail page spells it out:
   "Found 3h ago". That value is deliberately *not* used as ``date_posted``.

Dates
-----
The job detail page carries ``Published: YYYY-MM-DD``, which is the date the
listing was published. That — and only that — becomes ``date_posted``, tagged
``date_posted_origin='foorilla_published'`` so downstream code can tell it
apart from an employer-supplied ``feed`` timestamp. A listing whose detail page
was not fetched (the per-run detail budget is bounded) keeps ``date_posted``
NULL and origin ``'unknown'``. Foorilla's "found" age is preserved separately
in ``source_seen_age`` for diagnostics and never feeds freshness.
"""

import logging
import re
import time
from datetime import datetime, timezone

from bs4 import BeautifulSoup

from .base_scraper import BaseScraper

logger = logging.getLogger(__name__)

BASE_URL = 'https://foorilla.com'
LIST_PATH = '/hiring/jobs/'
USER_AGENT = 'JobTracker/1.0 (personal job search; honours robots.txt)'

#: Stored in ``Job.company`` when the source does not disclose the employer.
#: A sentinel rather than a guess; :mod:`services.dedupe` knows not to treat
#: two jobs that share it as the same employer.
UNDISCLOSED_COMPANY = 'Undisclosed employer (foorilla)'

#: Employment-type tags that disqualify a listing from a full-time new-grad
#: search (§21). Matched with word boundaries against the bracketed ``[...]``
#: employment tags only — a *skill* tag like "[Internal Tools]" must never be
#: read as "internship".
EXCLUDED_JOB_TYPE_RE = re.compile(
    r'\b(intern|internship|co[\s\-]?op|part[\s\-]?time|temporary|temp|'
    r'contract|contractor|freelance|volunteer|student|apprentice|seasonal)\b',
    re.I,
)

#: Tags that positively identify a full-time role.
FULL_TIME_RE = re.compile(r'\bfull[\s\-]?time\b', re.I)

#: Foorilla experience-level codes -> the repository's seniority vocabulary.
EXPERIENCE_LEVELS = {
    'EN': 'entry',
    'MI': 'mid',
    'SE': 'senior',
    'EX': 'executive',
}

# --- Location gating --------------------------------------------------------
# Conservative by design (§22): a listing is treated as US only on positive
# evidence. Anything else is left out rather than guessed into the US pool.

_US_STATES = {
    'alabama', 'alaska', 'arizona', 'arkansas', 'california', 'colorado',
    'connecticut', 'delaware', 'florida', 'georgia', 'hawaii', 'idaho',
    'illinois', 'indiana', 'iowa', 'kansas', 'kentucky', 'louisiana', 'maine',
    'maryland', 'massachusetts', 'michigan', 'minnesota', 'mississippi',
    'missouri', 'montana', 'nebraska', 'nevada', 'new hampshire', 'new jersey',
    'new mexico', 'new york', 'north carolina', 'north dakota', 'ohio',
    'oklahoma', 'oregon', 'pennsylvania', 'rhode island', 'south carolina',
    'south dakota', 'tennessee', 'texas', 'utah', 'vermont', 'virginia',
    'washington', 'west virginia', 'wisconsin', 'wyoming',
    'district of columbia',
}

_US_STATE_CODES = {
    'AL', 'AK', 'AZ', 'AR', 'CA', 'CO', 'CT', 'DC', 'DE', 'FL', 'GA', 'HI',
    'IA', 'ID', 'IL', 'IN', 'KS', 'KY', 'LA', 'MA', 'MD', 'ME', 'MI', 'MN',
    'MO', 'MS', 'MT', 'NC', 'ND', 'NE', 'NH', 'NJ', 'NM', 'NV', 'NY', 'OH',
    'OK', 'OR', 'PA', 'RI', 'SC', 'SD', 'TN', 'TX', 'UT', 'VA', 'VT', 'WA',
    'WI', 'WV', 'WY',
}

_US_COUNTRY_RE = re.compile(
    r'(?:^|[\s,(\-])(?:united\s+states(?:\s+of\s+america)?|u\.?s\.?a\.?|u\.?s\.?)'
    r'(?:$|[\s,)\-])',
    re.I,
)

#: Country / region tokens that rule a listing out. Deliberately broad on the
#: places Foorilla's feed is heavy in (LATAM, EMEA, APAC).
_NON_US_TOKENS = (
    'brasil', 'brazil', 'argentina', 'chile', 'colombia', 'peru', 'mexico',
    'méxico', 'uruguay', 'paraguay', 'bolivia', 'ecuador', 'venezuela',
    'canada', 'ontario', 'quebec', 'québec', 'british columbia', 'alberta',
    'united kingdom', 'england', 'scotland', 'wales', 'ireland', 'london',
    'germany', 'deutschland', 'berlin', 'munich', 'münchen', 'france',
    'paris', 'spain', 'españa', 'madrid', 'barcelona', 'portugal', 'lisbon',
    'italy', 'italia', 'netherlands', 'amsterdam', 'belgium', 'brussels',
    'switzerland', 'zurich', 'austria', 'vienna', 'poland', 'warsaw',
    'romania', 'bucharest', 'czech', 'prague', 'hungary', 'budapest',
    'sweden', 'stockholm', 'norway', 'oslo', 'denmark', 'copenhagen',
    'finland', 'helsinki', 'greece', 'athens', 'turkey', 'istanbul',
    'ukraine', 'israel', 'tel aviv', 'india', 'bangalore', 'bengaluru',
    'hyderabad', 'pune', 'chennai', 'mumbai', 'delhi', 'noida', 'gurgaon',
    'gurugram', 'pakistan', 'bangladesh', 'sri lanka', 'china', 'beijing',
    'shanghai', 'shenzhen', 'hong kong', 'taiwan', 'japan', 'tokyo',
    'korea', 'seoul', 'singapore', 'malaysia', 'penang', 'kuala lumpur',
    'indonesia', 'jakarta', 'philippines', 'manila', 'vietnam', 'thailand',
    'bangkok', 'australia', 'sydney', 'melbourne', 'new zealand',
    'south africa', 'nigeria', 'kenya', 'egypt', 'morocco', 'dubai',
    'united arab emirates', 'saudi', 'qatar', 'mys', 'deu', 'gbr', 'bra',
)


def is_us_location(location, is_remote=False):
    """True only on positive evidence that the worksite is in the US.

    ``Remote`` on its own is *not* evidence — Foorilla's feed carries
    "Remote", "Remote · GST hours" and "Remote, Brasil" alike. Remote passes
    only alongside a US country or state token.
    """
    text = (location or '').strip()
    if not text:
        return False
    lowered = text.lower()

    for token in _NON_US_TOKENS:
        if re.search(rf'(?:^|[\s,(\-/]){re.escape(token)}(?:$|[\s,)\-/])', lowered):
            return False

    if _US_COUNTRY_RE.search(text):
        return True

    for state in _US_STATES:
        if re.search(rf'(?:^|[\s,(\-]){re.escape(state)}(?:$|[\s,)\-])', lowered):
            return True

    # Two-letter codes are only trusted in a "City, ST" shape — a bare "IN"
    # is far more often India in this feed than Indiana, so require the comma.
    for match in re.finditer(r',\s*([A-Za-z]{2})(?:\b|$)', text):
        if match.group(1).upper() in _US_STATE_CODES:
            return True

    return False


def parse_published_date(text):
    """``Published: 2026-09-15`` -> an aware UTC datetime, else None."""
    if not text:
        return None
    match = re.search(r'(\d{4})-(\d{2})-(\d{2})', str(text))
    if not match:
        return None
    try:
        return datetime(
            int(match.group(1)), int(match.group(2)), int(match.group(3)),
            tzinfo=timezone.utc,
        )
    except ValueError:
        return None


def _bracket_tags(node):
    """All ``[Tag]`` strings inside a node, lowercased."""
    if node is None:
        return []
    return [t.strip().lower() for t in re.findall(r'\[([^\]]+)\]', node.get_text(' '))]


def _typed_tags(soup, tag_type):
    """Label text of every tag anchor carrying ``"tag_type": "<tag_type>"``.

    Foorilla's detail view renders employment type (``JTYP``), skills
    (``JSKI``), roles (``JROL``) and education (``JEDU``) with identical
    markup, distinguished only by the ``hx-vals`` payload. Reading the payload
    keeps an employment-type check from tripping over a skill name.
    """
    labels = []
    for anchor in soup.find_all('a', attrs={'hx-vals': True}):
        if f'"tag_type": "{tag_type}"' not in anchor.get('hx-vals', ''):
            continue
        text = anchor.get_text(' ', strip=True).strip('[]').strip()
        if text:
            labels.append(text.lower())
    return labels


def _context_tag(soup, context_key):
    """Value of the first ``context_key`` tag (e.g. ``EXPL`` -> ``SE``)."""
    for anchor in soup.find_all('a', attrs={'hx-vals': True}):
        payload = anchor.get('hx-vals', '')
        if f'"context_key": "{context_key}"' not in payload:
            continue
        match = re.search(r'"context_value":\s*"([^"]+)"', payload)
        if match:
            return match.group(1)
    return None


class FoorillaScraper(BaseScraper):
    """Foorilla's public "Latest" hiring feed.

    Behaves like the other full-feed adapters: one bounded fetch per run, then
    local filtering. ``search_jobs`` ignores its ``keyword`` argument for the
    same reason RemoteOK and Arbeitnow do — the endpoint returns one feed and
    re-requesting it per keyword would download the same payload N times.
    """

    def __init__(self, max_pages=None, detail_budget=None, request_delay=None):
        super().__init__()
        self.source_name = 'foorilla'
        from config.settings import Config

        self.base_url = BASE_URL
        self.max_pages = int(
            max_pages if max_pages is not None
            else getattr(Config, 'FOORILLA_MAX_PAGES', 2)
        )
        self.detail_budget = int(
            detail_budget if detail_budget is not None
            else getattr(Config, 'FOORILLA_DETAIL_BUDGET', 40)
        )
        self.request_delay = float(
            request_delay if request_delay is not None
            else getattr(Config, 'FOORILLA_REQUEST_DELAY', 1.0)
        )
        self.timeout = int(getattr(Config, 'FOORILLA_TIMEOUT', 30))
        self.session.headers.update({
            # Foorilla answers a browser User-Agent that runs no JavaScript
            # with a cookie challenge (403 since 2026-12). A client that says
            # what it is gets the same robots.txt-allowed public pages, so we
            # identify ourselves rather than pose as Chrome.
            'User-Agent': USER_AGENT,
            # The list and detail views are htmx fragments. Asking for the
            # fragment directly is what the site's own front end does and
            # returns the same public HTML without the page shell.
            'HX-Request': 'true',
            'Accept': 'text/html',
        })
        # Per-run counters, surfaced through `health_summary()` so the Sources
        # page can explain a small accept count instead of just showing one.
        self.reset_counters()

    # -- counters ----------------------------------------------------------
    def reset_counters(self):
        self.pages_fetched = 0
        self.listings_seen = 0
        self.skipped_non_us = 0
        self.skipped_employment_type = 0
        self.skipped_malformed = 0
        self.details_fetched = 0
        self.details_failed = 0
        self.last_error = None

    def health_summary(self):
        return {
            'pages_fetched': self.pages_fetched,
            'listings_seen': self.listings_seen,
            'skipped_non_us': self.skipped_non_us,
            'skipped_employment_type': self.skipped_employment_type,
            'skipped_malformed': self.skipped_malformed,
            'details_fetched': self.details_fetched,
            'details_failed': self.details_failed,
            'company_disclosed': False,
            'access': 'anonymous-public-pages',
        }

    def failure_message(self):
        if self.last_error:
            return f'Foorilla: {self.last_error}'
        if self.pages_fetched and not self.listings_seen:
            return 'Foorilla returned pages but no listings — markup may have changed'
        return None

    # -- fetching ----------------------------------------------------------
    def _fetch(self, path, params=None):
        url = path if path.startswith('http') else f'{self.base_url}{path}'
        response = self.safe_get(url, params=params, timeout=self.timeout)
        response.raise_for_status()
        return response.text

    def fetch_list_page(self, page=1):
        """Raw HTML for one page of the public Latest feed."""
        return self._fetch(LIST_PATH, params={'page': page} if page > 1 else None)

    def fetch_detail(self, path):
        return self._fetch(path)

    # -- parsing -----------------------------------------------------------
    def parse_job_listing(self, listing) -> dict:
        """Parse one ``<li>`` row from the Latest feed.

        Returns None for rows that are not job listings (the tab strip is also
        an ``<li>``) and for rows whose employment type disqualifies them.
        """
        anchor = listing.find('a', class_='terminal-title') if listing else None
        if anchor is None:
            return None
        detail_path = anchor.get('hx-get') or ''
        match = re.match(r'^/hiring/jobs/([a-z0-9\-]+)-(\d+)/$', detail_path)
        if not match:
            return None

        external_id = match.group(2)
        # The anchor also holds a "Featured" badge; drop the badges, keep the
        # text node that is the actual title.
        for badge in anchor.find_all('small'):
            badge.extract()
        title = re.sub(r'\s+', ' ', anchor.get_text(' ')).strip()
        if not title:
            self.skipped_malformed += 1
            return None

        meta_blocks = listing.find_all('div', class_='hstack')
        seen_age = None
        if meta_blocks:
            age_node = meta_blocks[0].find('div', class_='terminal-meta')
            if age_node:
                seen_age = re.sub(r'\s+', ' ', age_node.get_text(' ')).strip() or None

        tags, location, salary, is_remote = [], None, None, False
        if len(meta_blocks) > 1:
            lower = meta_blocks[1]
            tags = _bracket_tags(lower.find('div'))
            salary = self._parse_salary(lower)
            place = lower.find('div', class_='text-end')
            if place is not None:
                is_remote = bool(place.find('span', class_='text-success'))
                # Strip the [R]/[WH] marker spans before reading the text.
                for span in place.find_all('span'):
                    span.extract()
                location = re.sub(r'\s+', ' ', place.get_text(' ')).strip() or None

        job_type, experience = self._classify_tags(tags)
        if job_type == 'excluded':
            self.skipped_employment_type += 1
            return None

        job_url = f'{self.base_url}{detail_path}'
        job = self.create_job_dict(
            title=title,
            # Anonymous access never reveals the employer. Left as an explicit
            # sentinel rather than guessed from the slug.
            company=UNDISCLOSED_COMPANY,
            location=location or '',
            description='',
            job_url=job_url,
            # date_posted is filled in from the detail page's `Published:`
            # field, never from the list's "found N ago" age.
            date_posted=None,
            date_posted_origin='unknown',
            is_remote=is_remote,
            external_id=external_id,
            job_type=job_type,
            salary_min=(salary or {}).get('min'),
            salary_max=(salary or {}).get('max'),
            salary_predicted=(salary or {}).get('predicted'),
            source_url=job_url,
            application_url=job_url,
            description_partial=True,
        )
        job['detail_path'] = detail_path
        job['seniority_level'] = experience
        # Foorilla's own discovery age. Diagnostic only — see module docstring.
        job['source_seen_age'] = seen_age
        job['company_disclosed'] = False
        return job

    def _parse_salary(self, node):
        """Salary from the row badge, or None.

        A ``text-bg-secondary`` badge is Foorilla's *estimate* (the detail page
        spells it "(estimate)"); ``text-bg-success`` is the figure the posting
        itself carried. Estimates are kept but flagged via ``salary_predicted``,
        never presented as the employer's number, and only USD is stored —
        converting a currency would be inventing a figure.
        """
        badge = node.find('small', class_='text-bg-success')
        predicted = False
        if badge is None:
            badge = node.find('small', class_='text-bg-secondary')
            predicted = True
        if badge is None:
            return None
        text = badge.get_text(' ').strip()
        if not text.upper().startswith('USD'):
            return None
        amounts = re.findall(r'(\d+(?:\.\d+)?)\s*([KM])?', text.replace(',', ''))
        values = []
        for number, unit in amounts:
            try:
                value = float(number)
            except ValueError:
                continue
            if unit.upper() == 'K':
                value *= 1_000
            elif unit.upper() == 'M':
                value *= 1_000_000
            if value >= 1_000:
                values.append(int(value))
        if not values:
            return None
        return {'min': min(values), 'max': max(values), 'predicted': predicted}

    @staticmethod
    def _classify_tags(tags):
        """(job_type, seniority) from the bracketed row tags.

        Returns ``('excluded', ...)`` when the tags name an employment type
        this search does not want. An absent employment tag yields ``None`` —
        unknown, never assumed full-time.
        """
        for tag in tags:
            if EXCLUDED_JOB_TYPE_RE.search(tag):
                return 'excluded', None

        job_type = None
        for tag in tags:
            if FULL_TIME_RE.search(tag):
                job_type = 'full-time'
                break

        seniority = None
        for tag in tags:
            code = tag.strip().upper()
            if code in EXPERIENCE_LEVELS:
                seniority = EXPERIENCE_LEVELS[code]
                break
        return job_type, seniority

    def parse_list_page(self, html):
        """Every parsable listing on one Latest page."""
        soup = BeautifulSoup(html or '', 'html.parser')
        jobs = []
        for item in soup.find_all('li'):
            parsed = self.parse_job_listing(item)
            if parsed:
                jobs.append(parsed)
        # Count the rows that actually carried a job anchor — the tab strip is
        # an <li> too and must not inflate the discovered total.
        self.listings_seen += len(soup.select('a.terminal-title'))
        return jobs

    def parse_detail(self, html):
        """Published date, description and employment facts from a detail page.

        Only fields the page actually states are returned. The employer name is
        deliberately absent: anonymous access shows one initial.
        """
        soup = BeautifulSoup(html or '', 'html.parser')
        detail = {}

        for block in soup.find_all('div'):
            text = block.get_text(' ', strip=True)
            if text.startswith('Published:') and len(text) < 40:
                posted = parse_published_date(text)
                if posted:
                    detail['date_posted'] = posted
                    detail['date_posted_origin'] = 'foorilla_published'
                break

        sections = []
        for label in ('Tasks:', 'Perks/Benefits:', 'Skills/Tech stack required:',
                      'Education:', 'Role(s):'):
            node = soup.find('strong', string=re.compile(rf'^\s*{re.escape(label)}\s*$'))
            if node is None:
                continue
            body = []
            for sibling in node.find_next_siblings():
                if sibling.name == 'strong':
                    break
                text = re.sub(r'\s+', ' ', sibling.get_text(' ')).strip()
                if text and text != 'N/A':
                    body.append(text)
                if len(body) >= 3:
                    break
            if body:
                sections.append(f'{label}\n' + '\n'.join(body))
        if sections:
            detail['description'] = '\n\n'.join(sections)

        # Employment type and experience level come from the *typed* tags, not
        # from every bracketed string on the page. The detail view also renders
        # skills (JSKI), roles (JROL) and education (JEDU) in brackets, and a
        # skill named "[Internal Tools]" must never be read as an internship.
        job_type, seniority = self._classify_tags(_typed_tags(soup, 'JTYP'))
        if job_type == 'excluded':
            detail['job_type'] = 'excluded'
            return detail
        if job_type:
            detail['job_type'] = job_type

        level = _context_tag(soup, 'EXPL')
        if level and level.upper() in EXPERIENCE_LEVELS:
            detail['seniority_level'] = EXPERIENCE_LEVELS[level.upper()]
        return detail

    # -- public entry points ------------------------------------------------
    def search_jobs(self, keyword: str = None, location: str = None, page: int = 1) -> list:
        """One bounded pass over the public Latest feed.

        ``keyword`` is accepted for interface compatibility and ignored: this
        endpoint serves a single feed, so the manager filters locally.
        """
        jobs = []
        for page_number in range(1, self.max_pages + 1):
            try:
                html = self.fetch_list_page(page_number)
            except Exception as exc:
                self.last_error = str(exc)
                logger.error('Foorilla: page %s failed: %s', page_number, exc)
                break
            self.pages_fetched += 1
            page_jobs = self.parse_list_page(html)
            if not page_jobs:
                # Page 3+ is "Sign in to view more" for anonymous callers.
                logger.info(
                    'Foorilla: page %s carried no listings; stopping', page_number,
                )
                break
            jobs.extend(page_jobs)
            if page_number < self.max_pages:
                time.sleep(self.request_delay)

        kept = []
        for job in jobs:
            if not is_us_location(job.get('location'), job.get('is_remote')):
                self.skipped_non_us += 1
                continue
            kept.append(job)
        logger.info(
            'Foorilla: %s listings across %s page(s) -> %s US candidates '
            '(%s non-US, %s wrong employment type)',
            self.listings_seen, self.pages_fetched,
            len(kept), self.skipped_non_us, self.skipped_employment_type,
        )
        return kept

    def enrich_from_detail(self, jobs, budget=None):
        """Fetch detail pages for up to ``budget`` jobs.

        This is where ``date_posted`` comes from. Jobs beyond the budget keep
        an unknown posting date rather than borrowing one.
        """
        budget = self.detail_budget if budget is None else int(budget)
        enriched = []
        for job in jobs:
            path = job.get('detail_path')
            if not path or budget <= 0:
                enriched.append(job)
                continue
            budget -= 1
            try:
                detail = self.parse_detail(self.fetch_detail(path))
                self.details_fetched += 1
            except Exception as exc:
                self.details_failed += 1
                self.last_error = self.last_error or str(exc)
                logger.warning('Foorilla: detail %s failed: %s', path, exc)
                enriched.append(job)
                time.sleep(self.request_delay)
                continue

            if detail.get('job_type') == 'excluded':
                # The detail page named an employment type the list row did
                # not. Drop it rather than store a role that cannot be taken.
                self.skipped_employment_type += 1
                time.sleep(self.request_delay)
                continue
            for key in ('date_posted', 'date_posted_origin', 'description',
                        'job_type', 'seniority_level'):
                if detail.get(key):
                    job[key] = detail[key]
            if job.get('description'):
                job['description_partial'] = True
            enriched.append(job)
            time.sleep(self.request_delay)
        return enriched

    def scrape(self, keywords: list = None, locations: list = None) -> list:
        """Full run: list pages, local dedupe, then budgeted detail fetches."""
        self.reset_counters()
        jobs = self.search_jobs()

        seen, deduped = set(), []
        for job in jobs:
            key = job.get('external_id') or job.get('job_url')
            if key in seen:
                continue
            seen.add(key)
            deduped.append(job)

        return self.enrich_from_detail(deduped)
