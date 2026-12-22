"""Cross-source deduplication.

The same posting reaches us from an employer ATS, an aggregator and a feed with
different IDs and URLs. We collapse them to one job and prefer the official
employer posting, keeping the other source URLs for reference.
"""

import re
from urllib.parse import urlsplit

# Higher wins when choosing which duplicate to keep.
SOURCE_PRIORITY = {
    'greenhouse': 100, 'lever': 100, 'ashby': 100, 'smartrecruiters': 100,
    'ats': 95, 'workday': 90,
    'github_newgrad': 80, 'github_intern': 78,
    'themuse': 60, 'remotive': 55, 'remoteok': 55, 'arbeitnow': 50,
    # Freehire relays the employer's own posting URL, which beats an
    # aggregator redirect, but its record is never the employer's: every ATS
    # and curated feed above outranks it.
    'freehire': 45,
    'adzuna': 40, 'jsearch': 35,
    # Foorilla's public feed never names the employer, so any source that does
    # is the better record of the same posting.
    'foorilla': 32,
    'linkedin': 30, 'nuworks': 25,
}

#: Substrings that mark a stored company value as "the source did not say".
#: A sentinel like this is shared by every listing from that source, so it is
#: *not* an identity: two different employers both hiring a "Data Engineer"
#: would otherwise collapse into one row. See `is_undisclosed_company`.
UNDISCLOSED_COMPANY_MARKERS = ('undisclosed', 'confidential', 'not disclosed')


def is_undisclosed_company(company):
    """True when `company` is a placeholder rather than a real employer name."""
    text = (company or '').strip().lower()
    if not text:
        return True
    return any(marker in text for marker in UNDISCLOSED_COMPANY_MARKERS)

_COMPANY_SUFFIXES = re.compile(
    r'\b(inc|incorporated|llc|l\.l\.c|ltd|limited|corp|corporation|co|company|'
    r'plc|gmbh|holdings|group|technologies|technology|labs|solutions|services|'
    r'systems|software|global|usa|us)\b', re.I,
)
_LEVEL_TOKENS = re.compile(
    r'\b(i{1,3}|iv|v|1|2|3|senior|sr|junior|jr|associate|entry[\s\-]?level|'
    r'new grad(?:uate)?|university grad(?:uate)?|early career|full[\s\-]?time|'
    r'remote|hybrid|onsite|us|usa|2026|2027|intern|internship|co[\s\-]?op)\b',
    re.I,
)


def normalize_company(company):
    text = (company or '').lower()
    text = re.sub(r'[^a-z0-9\s]', ' ', text)
    text = _COMPANY_SUFFIXES.sub(' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def normalize_title(title):
    """Normalize a title for identity comparison.

    Bracketed text is kept, not discarded: employers use it to distinguish real
    postings ("... (Visual Search)" vs "... (Basic Ranking)") and dropping it
    collapses genuinely different jobs into one.
    """
    text = (title or '').lower()
    text = re.sub(r'[^a-z0-9\s]', ' ', text)
    text = _LEVEL_TOKENS.sub(' ', text)
    return re.sub(r'\s+', ' ', text).strip()


#: Hosts that serve identical paths for the same posting.
_HOST_ALIASES = {'job-boards.greenhouse.io': 'boards.greenhouse.io'}


def normalize_url(url):
    """Strip tracking params and trailing slashes so URLs compare equal.

    Query strings are dropped entirely (they carry per-scrape tracking ids), but
    identifiers that live in the path are preserved, so two different postings
    on the same board never collapse into one.
    """
    if not url:
        return ''
    try:
        parts = urlsplit(url)
    except ValueError:
        return url.strip().lower()
    host = parts.netloc.lower().removeprefix('www.')
    # Greenhouse serves the same posting from both board hosts; the ATS
    # scraper stores one and relays (Freehire, GitHub feeds) often the other.
    host = _HOST_ALIASES.get(host, host)
    path = parts.path.rstrip('/').lower()
    return f'{host}{path}'


_WORKDAY_HOST = re.compile(
    r'^(?P<tenant>[a-z0-9\-]+)\.wd\d+\.myworkday(?:jobs|site)\.com$', re.I)
#: Trailing ``_<requisition>`` of a Workday job path, with the ``-1`` / ``-2``
#: posting-instance suffix Workday adds when one requisition is published on
#: more than one career site (HPE's ``..._1203341`` and ``..._1203341-1``).
_WORKDAY_REQ = re.compile(r'_(?P<req>[A-Za-z]*-?\d{4,}[A-Za-z0-9]*?)(?:-\d{1,2})?/?$')


def workday_requisition_key(url):
    """``tenant|requisition`` for a Workday posting URL, else ``None``.

    One tenant's requisition number is one job, whichever of its career
    sites (``/External``, ``/Jobsathpe``, ``/WFMathpe``) a relay picked up.
    Relays name the employer inconsistently ("hpe" vs "Hewlett Packard
    Enterprise"), so the company+title key alone cannot catch this.
    """
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = _WORKDAY_HOST.match((parts.netloc or '').lower())
    if not host or '/job/' not in (parts.path or ''):
        return None
    req = _WORKDAY_REQ.search(parts.path)
    if not req:
        return None
    return f"{host.group('tenant').lower()}|{req.group('req').upper()}"


#: Oracle Cloud HCM ("Candidate Experience") host. The first label is the
#: employer's pod (``fa-evmr-saasfaprod1``, ``hdiy``) -- the stable company
#: identity, unlike the company name relays print for it.
_ORACLE_HOST = re.compile(
    r'^(?P<tenant>[a-z0-9\-]+)\.fa\.(?:[a-z0-9\-]+\.)*oraclecloud\.com$', re.I)
#: ``/hcmUI/CandidateExperience/<lang>/sites/<site>/job/<requisition>`` or the
#: ``.../requisitions/preview/<requisition>`` form of the same posting.
_ORACLE_REQ = re.compile(
    r'/hcmui/candidateexperience/[^/]+/sites/[^/]+/'
    r'(?:job|requisitions/preview)/(?P<req>[a-z0-9\-]+)/?$', re.I)


def oracle_requisition_key(url):
    """``tenant|requisition`` for an Oracle Cloud HCM posting URL, else ``None``.

    Like Workday, one pod publishes a requisition on several career sites:
    Nokia's 40412 was stored twice, from ``/sites/CX/job/40412`` and
    ``/sites/CX_1/job/40412``, with the company relayed once as "Nokia" and
    once as the career-site host. Neither the URL nor company+title caught it.
    """
    if not url:
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    host = _ORACLE_HOST.match((parts.netloc or '').lower())
    req = _ORACLE_REQ.search(parts.path or '') if host else None
    if not req:
        return None
    return f"{host.group('tenant').lower()}|{req.group('req').upper()}"


def requisition_key(url):
    """``ats|tenant|requisition`` for any ATS whose URL carries one, else ``None``.

    The ATS prefix keeps a Workday and an Oracle requisition with the same
    tenant label and number from ever comparing equal.
    """
    for ats, key_of in (('workday', workday_requisition_key),
                        ('oracle', oracle_requisition_key)):
        key = key_of(url)
        if key:
            return f'{ats}|{key}'
    return None


#: A relay that could not name the employer sometimes stores the career-site
#: host instead ("fa-evmr-saasfaprod1.fa.ocs.oraclecloud.com/CX").
_HOST_LIKE_COMPANY = re.compile(
    r'^[a-z0-9\-]+(?:\.[a-z0-9\-]+)+\.(?:com|net|io|org|co)(?:/\S*)?$', re.I)


def _clean_requisition(value):
    text = re.sub(r'\s+', '', str(value or '')).upper()
    return text or None


_COHORT_YEAR = re.compile(r'\b(20[2-3]\d)\b')


def cohort_conflict(title_a, title_b):
    """True when both titles name a cohort year and the years differ.

    ``normalize_title`` drops the year so "New Grad 2027" variants merge, but
    a 2026 cohort and a 2027 cohort are different openings.
    """
    years_a = set(_COHORT_YEAR.findall(title_a or ''))
    years_b = set(_COHORT_YEAR.findall(title_b or ''))
    return bool(years_a and years_b and years_a != years_b)


def _locations_compatible(a, b):
    if not a or not b:
        return True
    a, b = a.lower(), b.lower()
    return a in b or b in a or location_token(a) == location_token(b)


def identifiers_conflict(candidate, job_data):
    """True when two postings carry identifiers that say they differ:
    different employer requisition ids, or different cohort years. Fuzzy
    matching (company + title + place) only runs when this is False."""
    get = job_data.get if isinstance(job_data, dict) else lambda k, d=None: getattr(job_data, k, d)
    req_a = _clean_requisition(getattr(candidate, 'requisition_id', None))
    req_b = _clean_requisition(get('requisition_id'))
    if req_a and req_b and req_a != req_b:
        return True
    return cohort_conflict(getattr(candidate, 'title', None), get('title'))


def same_requisition(candidate, job_data):
    """Same employer + same employer requisition id, at a compatible place.
    One requisition posted for materially different locations (two cities,
    not a city and its state) stays two jobs.

    The title is deliberately not compared: employer + requisition is the
    preferred identity, so a requisition the employer renames ("Associate
    Data Engineer" -> "... (December 2026 Grads)") stays one record and the
    rename is recorded as a change (services/changes). The cohort-year guard
    still protects the fuzzy branches, where no identifier exists."""
    req = _clean_requisition(job_data.get('requisition_id'))
    company = job_data.get('company')
    if not req or is_undisclosed_company(company):
        return False
    if _clean_requisition(getattr(candidate, 'requisition_id', None)) != req:
        return False
    if normalize_company(getattr(candidate, 'company', None)) != normalize_company(company):
        return False
    if postings_differ(candidate, job_data):
        return False
    return _locations_compatible(getattr(candidate, 'location', None), job_data.get('location'))


def postings_differ(candidate, job_data):
    """Two postings from the same source with different posting ids.

    Measured 2026-11-30: some employers reuse one requisition id across
    unrelated postings (a Greenhouse "Business Partner Analyst" and a
    "Software Engineer" at one company; the same remote role in Estonia and
    in Ireland). The board's own posting id still tells them apart, so a
    shared requisition never folds them into one record.
    """
    source_a = (getattr(candidate, 'source', None) or '').lower()
    source_b = (job_data.get('source') or '').lower()
    id_a = (getattr(candidate, 'external_id', None) or '').strip()
    id_b = (job_data.get('external_id') or '').strip()
    return bool(source_a and source_a == source_b and id_a and id_b and id_a != id_b)


def company_looks_like_host(company):
    """True when the stored company is a hostname, not an employer name."""
    return bool(_HOST_LIKE_COMPANY.match((company or '').strip()))


def location_token(location):
    """A coarse location token: state abbreviation, 'remote', or first city word."""
    text = (location or '').lower()
    if not text.strip():
        return ''
    if re.search(r'\bremote\b|\banywhere\b|work from home', text):
        return 'remote'
    state = re.search(r'\b([a-z]{2})\b\s*$', text.strip())
    if state:
        return state.group(1)
    return re.split(r'[,/|]', text)[0].strip()[:20]


def build_dedupe_key(job):
    """Stable identity for a posting, independent of which source found it."""
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    raw_company = get('company')
    # An undisclosed employer is not an identity. Keying on it would give every
    # "Data Engineer" from that source the same dedupe key and merge unrelated
    # postings; the URL below is a real identifier for each one.
    company = (
        '' if is_undisclosed_company(raw_company)
        else normalize_company(raw_company)
    )
    title = normalize_title(get('title'))
    where = location_token(get('location'))
    if not company or not title:
        # Fall back to the URL so we at least dedupe re-discoveries.
        return normalize_url(get('job_url') or get('application_url')) or None
    return f'{company}|{title}|{where}'


def source_rank(source):
    return SOURCE_PRIORITY.get((source or '').lower(), 20)


def prefer(existing_source, new_source):
    """True when the new source is a more authoritative origin."""
    return source_rank(new_source) > source_rank(existing_source)
