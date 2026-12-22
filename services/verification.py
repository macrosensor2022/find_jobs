"""Application-URL and job-active verification.

We only ever check URLs we already hold. Nothing here bypasses a login,
CAPTCHA or rate limit; a page we cannot read is reported as unreachable
rather than guessed.
"""

import logging
import re
import time
from datetime import datetime, timezone

import requests

from config.settings import Config

logger = logging.getLogger(__name__)

_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/122.0 Safari/537.36'
    ),
    'Accept': 'text/html,application/xhtml+xml',
}

# Phrases ATS pages show when a requisition is closed.
_CLOSED_PATTERNS = [
    r'no longer accepting applications',
    r'this (?:job|position|role|requisition) (?:is|has been) (?:closed|filled|expired)',
    r'job (?:posting )?(?:not found|no longer available|has expired)',
    r'position (?:is )?no longer (?:available|open)',
    r'we are no longer accepting',
    r'this posting (?:is|has) (?:closed|expired)',
]

VERIFIED = 'verified'
DEAD = 'dead'
BLOCKED = 'blocked'
REDIRECTED = 'redirected'
UNKNOWN = 'unknown'
UNREACHABLE = 'unreachable'

# Only a URL we fetched and read counts as applyable. Everything else — a
# login wall, a rate limit, a timeout, a redirect we could not follow to a
# real posting — is reported as what it is, and Apply stays disabled.
APPLYABLE_STATUSES = {VERIFIED}

STATUS_LABELS = {
    VERIFIED: 'Apply link checked and reachable',
    DEAD: 'Posting is closed or the page is gone',
    BLOCKED: 'Site blocked the check (login wall or rate limit)',
    REDIRECTED: 'Link redirects elsewhere — confirm it before applying',
    'unverified': 'Could not reach the page',
    UNKNOWN: 'Not checked yet',
}


def _same_posting(requested, final):
    """True when a redirect stayed on the same posting.

    ATS boards routinely bounce http→https, add a locale prefix, or append a
    tracking segment. Those are the same posting. A redirect to a different
    host, or to something that looks like a generic careers landing page, is
    not — and the user should confirm it themselves before applying.
    """
    from urllib.parse import urlsplit

    try:
        a, b = urlsplit(requested), urlsplit(final)
    except ValueError:
        return True
    host_a = _HOST_ALIASES.get(a.netloc.lower().removeprefix('www.'),
                               a.netloc.lower().removeprefix('www.'))
    host_b = _HOST_ALIASES.get(b.netloc.lower().removeprefix('www.'),
                               b.netloc.lower().removeprefix('www.'))
    if host_a != host_b:
        return False
    # Same host but bounced to the board root / a generic listing page.
    path_b = b.path.rstrip('/').lower()
    if path_b in ('', '/jobs', '/careers', '/search', '/positions'):
        return False
    if _GENERIC_PAGE_PATH.search(path_b) or _GENERIC_PAGE_QUERY.search(b.query or ''):
        return False
    # A closed Greenhouse/Lever/Ashby posting bounces to the board itself:
    # the requested path continued past the final one, so the posting id
    # was dropped on the way.
    path_a = a.path.rstrip('/').lower()
    if path_b and path_a.startswith(path_b + '/') and _POSTING_ID.search(path_a[len(path_b):]):
        return False
    return True


#: One ATS serving the same posting under two hosts. Greenhouse moved its
#: boards from boards.greenhouse.io to job-boards.greenhouse.io and bounces
#: the old one, path unchanged; that read as "redirected to a different page"
#: (Relativity Space, 2026-11-30).
_HOST_ALIASES = {'boards.greenhouse.io': 'job-boards.greenhouse.io'}

#: Final paths that are a listing or search, not one posting.
_GENERIC_PAGE_PATH = re.compile(
    r'/(?:jobs|careers|openings|positions|search|job-search|search-results|'
    r'results|joblist|job-list|opportunities)(?:/search)?$')
#: Greenhouse appends ``?error=true`` when it bounces a closed posting.
_GENERIC_PAGE_QUERY = re.compile(r'(?:^|&)error=true\b', re.I)
#: A path segment that identifies one posting (numeric id or a UUID).
_POSTING_ID = re.compile(r'/(?:\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}-)', re.I)


def _get(http, url, timeout):
    try:
        return http.get(url, headers=_HEADERS, timeout=timeout, allow_redirects=True)
    except requests.exceptions.SSLError:
        return http.get(url, headers=_HEADERS, timeout=timeout,
                        allow_redirects=True, verify=False)


def verify_url(url, timeout=10, session=None, retries=None, backoff=None, keep_body=False):
    """Check a single application URL.

    Returns a dict: {url_status, verification_status, http_status, detail}
    where url_status is one of verified / dead / blocked / redirected /
    unverified / unknown. Only 'verified' enables Apply.

    ``keep_body`` adds the page's (lower-cased, truncated) text as ``body``
    to a verified result, for services/apply_link's content check: an HTTP
    200 alone does not show that the page is this requisition or that it
    has an application path.
    """
    if retries is None:
        retries = getattr(Config, 'VERIFY_TRANSIENT_RETRIES', 1)
    if backoff is None:
        backoff = getattr(Config, 'VERIFY_RETRY_BACKOFF_SECONDS', 1.5)
    if not url:
        return {
            'url_status': UNKNOWN,
            'verification_status': 'unverified',
            'http_status': None,
            'detail': 'No application URL stored',
        }

    if any(re.search(p, url, re.I) for p in getattr(Config, 'UNCHECKED_LINK_PATTERNS', ())):
        return {
            'url_status': 'unverified',
            'verification_status': 'unverified',
            'http_status': None,
            'detail': ("Relay redirect — not fetched (it would register as an application on "
                       "the relay); the employer's own posting decides"),
        }

    http = session or requests
    # A timeout, a dropped connection or a 5xx says nothing about the posting,
    # so it is retried with a short backoff before it is reported.
    attempts = 1 + max(0, int(retries))
    for attempt in range(attempts):
        if attempt:
            time.sleep(backoff * attempt)
        try:
            response = _get(http, url, timeout)
        except Exception as exc:
            result = _unreachable(str(exc))
            continue
        if response.status_code >= 500:
            result = _unreachable(f'HTTP {response.status_code} — server error',
                                  response.status_code)
            continue
        break
    else:
        result['attempts'] = attempts
        return result

    status = response.status_code
    if status in (404, 410):
        return {
            'url_status': DEAD,
            'verification_status': 'expired',
            'http_status': status,
            'detail': f'HTTP {status} — page no longer exists',
        }
    if status in (401, 403, 429):
        # Access-controlled or rate-limited: not evidence the job is gone, and
        # not evidence it is live either. Reported as blocked, Apply stays off.
        return {
            'url_status': BLOCKED,
            'verification_status': 'unreachable',
            'http_status': status,
            'detail': (
                f'HTTP {status} — the site blocked the check '
                '(login wall or rate limit), so the posting could not be read'
            ),
        }
    body = ''
    try:
        body = (response.text or '')[:200000].lower()
    except Exception:
        body = ''

    for pattern in _CLOSED_PATTERNS:
        match = re.search(pattern, body)
        if match:
            return {
                'url_status': DEAD,
                'verification_status': 'expired',
                'http_status': status,
                'detail': f'Page says: "{match.group(0)}"',
            }

    final_url = getattr(response, 'url', None) or url
    if final_url != url and not _same_posting(url, final_url):
        return {
            'url_status': REDIRECTED,
            'verification_status': 'redirected',
            'http_status': status,
            'final_url': final_url,
            'detail': (
                f'HTTP {status} — redirected to a different page ({final_url}). '
                'The original posting may have moved or closed.'
            ),
        }

    result = {
        'url_status': VERIFIED,
        'verification_status': 'active',
        'http_status': status,
        'final_url': final_url,
        'detail': f'HTTP {status} — page reachable, no closure notice found',
    }
    if keep_body:
        result['body'] = body
    return result


def _unreachable(detail, status=None):
    return {
        'url_status': 'unverified',
        'verification_status': UNREACHABLE,
        'http_status': status,
        'detail': detail,
    }


def apply_verification(job, result):
    """Write a verification result onto a Job model instance.

    A transient failure (timeout, connection error, 5xx) is not evidence
    about the posting, so it never downgrades a link that was verified
    before: the status is kept as last-known-good and ``last_verified_at``
    keeps the time of that last real read. The lifecycle then ages it into
    NEEDS_VERIFICATION once ``VERIFY_STALE_AFTER_HOURS`` passes, rather than
    the link being reported as freshly verified or as unreachable.
    """
    now = datetime.now(timezone.utc)
    job.application_url_checked_at = now
    if (result.get('verification_status') == UNREACHABLE
            and (getattr(job, 'application_url_status', None) or '') == VERIFIED):
        return job
    job.application_url_status = result['url_status']
    job.verification_status = result['verification_status']
    if result['url_status'] != 'unverified':
        # Only an actual answer from the page is a verification.
        job.last_verified_at = now
    if result['verification_status'] == 'expired':
        job.is_expired = True
    return job
