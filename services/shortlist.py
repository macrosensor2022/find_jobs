"""The actionable shortlist: up to ten jobs worth acting on now.

A read model over what the pipeline already stored. It screens with the
existing eligibility verdict (``services/eligibility``) rather than a second
set of rules, orders the survivors with the user's own weights
(``Config.SHORTLIST_WEIGHTS``) and never writes a score, band or verdict back.
The global priority blend and bands (AGENTS.md #15/#16) are untouched.

What it adds is the user's brief, applied per requisition:

* **Screen before ranking.** Internships, co-ops and other non-full-time
  roles, obviously senior roles, closed postings, links that resolve to a
  generic page, citizenship / clearance / future-sponsorship refusals, OPT
  exclusions and start or graduation conflicts never reach the primary list.
  Every exclusion is counted under its reason, so nothing is dropped silently.
* **Three authorization questions, kept apart.** Initial OPT, STEM OPT and
  sponsorship after OPT each carry their own state and quoted evidence. A
  bare "no sponsorship" is preserved word for word and surfaced as a
  *restricted lead*, never read as an OPT refusal (#40). Silence is
  "Unknown — ask recruiter", and never a reason to drop a strong match.
* **Time windows.** The last 24 hours first, then 72 hours, then 7 days, by
  the employer's posting date. A posting with no date is never treated as
  dated: it can only enter the 7-day window, on our first-seen time, and says
  so. Strong older postings with an explicit 2027 window get their own
  section; new finds and jobs we already knew are shown apart.
* **Confidence.** Missing information lowers confidence, and a little of the
  order, so an assessed posting outranks an equal-scoring unread one.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

import functools

from config.settings import Config
from services import apply_link
from services import eligibility as elig
from services import experience as exp
from services import posting_facts as pf
from services.dedupe import is_undisclosed_company
from services.text_utils import clean_html, word_present

#: Cohort classes, in rank order (user brief, 2026-11-30). Eligibility is
#: decided first: a conflict never competes with a match on fit or freshness.
CONFIRMED, LIKELY, EARLY, CONFLICT = 'confirmed', 'likely', 'early_career', 'conflict'
CATEGORY_LABELS = {
    CONFIRMED: 'Confirmed cohort match',
    LIKELY: 'Likely cohort match',
    EARLY: 'Early-career lead',
    CONFLICT: 'Timing or eligibility conflict',
}
_CATEGORY_RANK = {CONFIRMED: 0, LIKELY: 1, EARLY: 2}
#: Screen reasons that are an explicit requirement the candidate does not
#: meet. On a target role they are shown in the conflict group, quoted, not
#: hidden; everything else the screen catches stays a counted exclusion.
CONFLICT_REASONS = ('citizenship_or_clearance', 'future_sponsorship_refused',
                    'unrestricted_authorization', 'opt_excluded',
                    'start_or_grad_conflict', 'degree_mismatch')
#: "2027 New Grad", "Class of 2027", "graduating ... 2027", "2027 start".
_EXPLICIT_2027 = re.compile(
    r'(?:new\s+(?:college\s+)?grad\w*|university\s+grad\w*|graduat\w*|grads?\b|class\s+of|'
    r'cohort|early[\s\-]career|campus|start\w*)[^.]{0,40}\b2027\b'
    r'|\b2027\b[^.]{0,40}(?:new\s+grad\w*|grad\w*|cohort|class\b|start\w*|university|campus)',
    re.I)

APPLY_NOW = 'Apply now'
CONFIRM = 'Confirm with recruiter'
REVIEW_EXPERIENCE = 'Review experience'
STRETCH = 'Stretch'
ACTIONS = (APPLY_NOW, CONFIRM, REVIEW_EXPERIENCE, STRETCH)

UNKNOWN_ASK = 'Unknown — ask recruiter'
CONFIRM_START = 'Confirm start date'

#: Exclusion reasons, in the order they are checked (first hit wins).
EXCLUSION_LABELS = {
    'closed': 'Closed requisition or dead employer link',
    'link_generic': 'Employer link resolves to a generic page or another job',
    'not_full_time': 'Internship, co-op, part-time or other non-full-time role',
    'school_restricted': "Open only to another school's students",
    'staffing_contract': 'Contract / C2C / 1099 arrangement (incompatible with OPT / STEM OPT employment)',
    'experience_minimum': 'Hard 2+ year experience minimum with no alternative you meet',
    'senior': 'Obviously senior, or asks for more than 3 years',
    'citizenship_or_clearance': 'Citizenship, clearance or permanent authorization required',
    'future_sponsorship_refused': 'No sponsorship now or in the future',
    'unrestricted_authorization': 'Requires unrestricted U.S. work authorization for the '
                                  'whole of the employment',
    'opt_excluded': 'Posting excludes F-1 / OPT / STEM OPT candidates',
    'start_or_grad_conflict': 'Fixed start or graduation window you cannot meet',
    'degree_mismatch': 'Degree requirement you do not meet',
    'non_us': 'Worksite outside the United States',
    'off_target_role': 'Not a target role, or the duties lack SQL / Python / pipeline / reporting work',
}

_INTERN = re.compile(r'\b(?:intern|interns|internship|co-?op|apprentice(?:ship)?|fellowship)\b', re.I)
_SENIOR = re.compile(r'\b(?:senior|sr\.?|staff|principal|lead|manager|director|head of|'
                     r'architect|vp|vice president|iii|iv)\b', re.I)
#: "Data Engineer 4", "Analyst III": a numbered level of 3 or more.
_SENIOR_LEVEL = re.compile(r'\b(?:engineer|developer|analyst|scientist|administrator|dba)'
                           r'\s*,?\s*(?:3|4|5|6|iii|iv|v|vi)\b', re.I)
_STAFFING = re.compile(r'\b(?:c2c|corp[\s\-]to[\s\-]corp|1099)\b', re.I)
_HARD_BLOCK = re.compile(r'citizen|clearance|permanent|green card|itar|export', re.I)
#: "... - Georgia Tech Only", "(MIT students only)": open to one school.
_SCHOOL_ONLY = re.compile(
    r'(?i:\b(?:university|college|institute|tech|state|school|students|grads)\b[^|]{0,30}\bonly\b)'
    r'|\b[A-Z]{2,6}\s+(?:students\s+)?(?i:only)\b')


# ---------------------------------------------------------------------------
# Per-job facts
# ---------------------------------------------------------------------------

def _utc(value):
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _iso(value):
    value = _utc(value)
    return value.isoformat() if value else None


def _hours_since(value, now):
    value = _utc(value)
    return None if value is None else max(0.0, (now - value).total_seconds() / 3600)


def _breakdown(job):
    try:
        data = json.loads(job.priority_breakdown or '{}')
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _json(value, default):
    try:
        data = json.loads(value) if value else default
    except (TypeError, ValueError):
        return default
    return data if isinstance(data, type(default)) else default


def title_group(title):
    """'A' / 'B' / 'C' for a target title, else None (token-aware, #17)."""
    text = (title or '').lower()
    for group in ('A', 'B', 'C'):
        if any(word_present(phrase, text) for phrase in Config.SHORTLIST_TITLE_GROUPS[group]):
            return group
    return None


def duty_signals(text):
    """Distinct SQL / Python / pipeline / reporting duty signals in a posting."""
    text = (text or '').lower()
    return sorted({s for s in Config.SHORTLIST_DUTY_SIGNALS if word_present(s, text)})


def early_career_signals(title, text):
    blob = f'{title or ""} {text or ""}'.lower()
    return [s for s in Config.SHORTLIST_EARLY_CAREER_SIGNALS if word_present(s, blob)]


def preferred_location(location):
    text = (location or '').lower()
    return any(re.search(p, text) for p in Config.SHORTLIST_PREFERRED_LOCATIONS)


def hub_metro(location):
    text = (location or '').lower()
    for name, pattern in getattr(Config, 'DEPRIORITIZED_METROS', []):
        if re.search(pattern, text):
            return name
    return None


def interest_industry(job, text):
    if (job.industry or '') in Config.SHORTLIST_INTEREST_INDUSTRIES:
        return job.industry_label or job.industry
    blob = f'{job.company or ""} {text[:3000]}'.lower()
    for keyword in Config.SHORTLIST_INTEREST_KEYWORDS:
        if word_present(keyword, blob):
            return keyword
    return None


def core_skills(text):
    """The user's core skills (``SHORTLIST_CORE_SKILLS``) a posting asks for."""
    text = (text or '').lower()
    return [label for label, terms in Config.SHORTLIST_CORE_SKILLS.items()
            if any(word_present(term, text) for term in terms)]


@functools.lru_cache(maxsize=4096)
def _text_signals(title, description):
    """Every description-derived signal the shortlist reads, computed once per
    (title, description) and cached in-process: the regex scans were ~60% of
    a Today load and the text only changes when a refresh rewrites it."""
    text = clean_html(description)
    return {
        'text': text,
        'duties': duty_signals(text),
        'skills': core_skills(text),
        'early': early_career_signals(title, text[:4000]),
        'title_early': early_career_signals(title, ''),
        'text_early': [s for s in early_career_signals('', text[:4000])
                       if s not in ('2027', 'associate')],
    }


@functools.lru_cache(maxsize=4096)
def _extracted(title, description, location, remote_type):
    return pf.extract(title, description, location, remote_type)


@functools.lru_cache(maxsize=4096)
def _requirement_cached(title, description):
    return exp.requirement_evidence(title, description)


def requirement_for(job):
    """The experience requirement against the candidate's profile, read from
    the posting text (services/experience.requirement_evidence)."""
    return _requirement_cached(job.title or '', job.description or '')


def experience_block(requirement):
    """The card's experience evidence: status, the posting's words for the
    required and preferred figures, any alternative or exception, and what
    kinds of experience qualify next to what the candidate has."""
    req = requirement or {}
    have = exp.candidate_experience()
    qualifies = [dict(q, yours=have.get(q['kind'], [])) for q in req.get('qualifies') or []]
    return {
        'status': req.get('status'),
        'label': req.get('label'),
        'reason': req.get('reason'),
        'required': req.get('required'),
        'preferred': req.get('preferred'),
        'alternative': req.get('alternative'),
        'exception': req.get('exception'),
        'new_grad': req.get('new_grad'),
        'qualifies': qualifies,
    }


def facts_for(job):
    """Stored posting facts, or extracted (and cached in-process) for a row
    scored before they existed. Read-only either way."""
    raw = getattr(job, 'posting_facts', None)
    if raw:
        try:
            data = json.loads(raw)
            if isinstance(data, dict) and data.get('version') == pf.VERSION:
                return data
        except (TypeError, ValueError):
            pass
    return _extracted(job.title or '', job.description or '', job.location or '',
                      job.remote_type or '')


def _floor():
    grad = elig.graduation_date()
    earliest = elig.earliest_start_date()
    if grad and earliest:
        return grad, (earliest if earliest > grad else grad)
    return grad, earliest or grad


def timing_evidence(facts):
    """Graduation window, start window and June compatibility, each with the
    posting's own words. June compatibility is claimed only when the stated
    start window supports it; otherwise the start is "unknown"."""
    grad, floor = _floor()
    graduation = pf.graduation_fit(facts, (grad.year, grad.month)) if grad else None
    start = pf.start_fit(facts, (floor.year, floor.month)) if floor else None
    cohort = (facts or {}).get('cohort') or {}
    floor_label = floor.strftime('%B %Y') if floor else 'your earliest start'
    if start and start[0] == 'supports':
        start_label = f'{floor_label} start supported — {start[1]}'
    elif start and start[0] == 'conflict':
        start_label = start[1]
    elif start:
        start_label = f'{floor_label} start unconfirmed — {start[1]}'
    else:
        start_label = f'{floor_label} start unconfirmed — the posting does not state a start date'
    grad_label = grad.strftime('%B %Y') if grad else 'your graduation'
    state = graduation[0] if graduation else None
    if state == 'includes':
        match_label = f'Explicit {grad_label} graduation match'
    elif state == 'earlier':
        match_label = f'Excludes your {grad_label} cohort'
    elif cohort.get('label') or state:
        match_label = f'Names a cohort, but a {grad_label} graduation is not confirmed'
    else:
        match_label = 'Generic early-career listing — no graduation window stated'
    return {
        'match_label': match_label,
        'cohort': cohort.get('label'),
        'cohort_evidence': cohort.get('evidence'),
        'graduation': ({'state': graduation[0], 'reason': graduation[1], 'evidence': graduation[2]}
                       if graduation else
                       {'state': None, 'reason': 'No graduation window stated', 'evidence': None}),
        'start': ({'state': start[0], 'reason': start[1], 'evidence': start[2]}
                  if start else
                  {'state': None, 'reason': 'No start date stated', 'evidence': None}),
        'june': ('supported' if start and start[0] == 'supports'
                 else 'conflict' if start and start[0] == 'conflict' else 'unknown'),
        'start_label': start_label,
    }


def arrangement_summary(job, facts):
    """Work arrangement and any remote / commuting restriction, quoted."""
    data = (facts or {}).get('work_arrangement') or {}
    kind = data.get('type') or (job.remote_type if job.remote_type not in (None, 'unknown') else None)
    notes = []
    if data.get('allowed_states'):
        notes.append('Limited to ' + ', '.join(data['allowed_states']))
    if data.get('excluded_states'):
        notes.append('Not hiring in ' + ', '.join(data['excluded_states']))
    if data.get('commute'):
        notes.append('Office attendance / commuting required')
    maine = data.get('maine') if kind == 'remote' else None
    if kind == 'remote' and maine is None:
        maine = 'unknown'
    maine_label = {'eligible': 'Maine: eligible per the posting',
                   'not_eligible': 'Maine: not eligible per the posting',
                   'unknown': 'Maine eligibility unknown — not stated'}.get(maine)
    return {
        'type': kind,
        'restrictions': notes,
        'maine': maine,
        'maine_label': maine_label,
        'evidence': data.get('evidence'),
        'commute_evidence': data.get('commute'),
    }


def classify(job, facts, verdict, timing, title_early, text_early, skills, requirement=None):
    """``(category, reasons)`` — one of the four cohort classes, or
    ``(None, reasons)`` for a target role nothing places in them.

    Eligibility comes first: any explicit requirement the candidate does not
    meet makes it a conflict, whatever its fit or freshness.
    """
    conflicts = []
    if timing['graduation']['state'] == 'earlier':
        conflicts.append(timing['graduation']['reason'])
    if timing['start']['state'] == 'conflict':
        conflicts.append(timing['start']['reason'])
    degree = pf.degree_fit(facts)
    if degree[0] == 'conflict':
        conflicts.append(degree[1])
    for name in ('authorization', 'opt', 'stem_opt', 'timing', 'degree', 'experience'):
        check = _check(verdict, name)
        if check.get('status') == elig.FAIL and check.get('reason') not in conflicts:
            conflicts.append(check.get('reason'))
    if conflicts:
        return CONFLICT, conflicts

    graduation = timing['graduation']['state']
    if graduation == 'includes' and degree[0] in ('fits', 'not_stated'):
        reasons = [timing['graduation']['reason'], degree[1]]
        return CONFIRMED, reasons
    blob = f'{job.title or ""}. {(job.description or "")[:6000]}'
    explicit = _EXPLICIT_2027.search(clean_html(blob))
    if graduation == 'includes':
        return LIKELY, [timing['graduation']['reason'], degree[1]]
    if graduation == 'later' or explicit:
        reasons = [timing['graduation']['reason'] if graduation else
                   f'Names a 2027 cohort ("{explicit.group(0).strip()[:80]}") without a full '
                   'graduation window, degree level or start date']
        return LIKELY, reasons

    years = _required_years(job, requirement)
    years_ok = years is None or years <= Config.SHORTLIST_EARLY_MAX_YEARS
    match_skills = (_json(job.match_breakdown, {}) or {}).get('skills') or 0
    strong = len(skills) >= Config.SHORTLIST_STRONG_SKILLS or match_skills >= 70
    stated_junior = years is not None and years <= Config.SHORTLIST_EARLY_MAX_YEARS
    if (title_early or text_early or stated_junior) and years_ok and strong:
        signal = (f'title says "{title_early[0]}"' if title_early
                  else f'posting says "{text_early[0]}"' if text_early
                  else f'asks for {years:g} year(s)')
        return EARLY, [f'Early-career signal: {signal}; requirements checked: '
                       + (f'{years:g} year(s) required' if years is not None
                          else 'no years-of-experience requirement stated'),
                       'Matches ' + ', '.join(skills) if skills else 'Skills matched on the posting']
    if not years_ok:
        return None, [f'Asks for {years:g} years — above the early-career range']
    if not strong:
        return None, ['Skills overlap too thin for an early-career lead']
    return None, ['No 2027 cohort, early-career signal or junior requirement stated']


def _check(verdict, name):
    return ((verdict or {}).get('checks') or {}).get(name) or {}


def _required_years(job, requirement):
    """The minimum that binds this candidate: the requirement analysis when
    the posting was read (a master's path with 0 years is 0), else the
    stored figure."""
    req = requirement or {}
    if req.get('status') and req.get('status') != exp.UNVERIFIED:
        return req.get('effective_years')
    return job.required_years


def _quote(check):
    """The posting's own words: the matched phrase, or its sentence when the
    phrase alone ("Sponsorship") would not say anything."""
    matched = (check.get('matched_text') or '').strip()
    evidence = re.sub(r'\s+', ' ', check.get('evidence') or '').strip()
    if not evidence:
        return matched or None
    at = evidence.lower().find(matched.lower()) if matched else -1
    if at < 0:
        return matched if len(matched) >= 25 else evidence[:300] or matched or None
    # The words around the match, cut at word boundaries: the phrase alone
    # can drop its scope ("unrestricted U.S. work authorization" without
    # "... for the duration of employment"), and a raw window began mid-word
    # ("tness benefits ... We do sponsor").
    start = max(0, at - 90)
    end = min(len(evidence), at + len(matched) + 130)
    if start > 0:
        space = evidence.find(' ', start, at)
        start = space + 1 if space != -1 else at
    if end < len(evidence):
        space = evidence.rfind(' ', at + len(matched), end)
        end = space if space > 0 else end
    return (('…' if start else '') + evidence[start:end].strip()
            + ('…' if end < len(evidence) else ''))


def authorization_fields(job, verdict):
    """Initial OPT, STEM OPT and future sponsorship, as three separate fields.

    Each is ``{state, label, evidence, source}``; evidence is the posting's
    own words where it said something, and ``source`` is the requisition's
    URL. Employer history (LCA filings, E-Verify list) is reported separately
    as a secondary signal and never changes any of the three.
    """
    url = job.application_url or job.job_url
    fields = {}
    restricted = is_restricted(verdict)
    for key, name in (('initial_opt', 'opt'), ('stem_opt', 'stem_opt'),
                      ('future_sponsorship', 'authorization')):
        check = _check(verdict, name)
        status = check.get('status')
        evidence = _quote(check)
        if key == 'future_sponsorship' and restricted:
            # Generic "no sponsorship": flagged on sponsorship, quoted word for
            # word. It says nothing about OPT or STEM OPT, which keep their
            # own (usually unknown) states (#40).
            state, label = 'not_offered', ('Posting says it does not sponsor — applies to '
                                           'sponsorship after OPT; OPT itself is not addressed')
        elif status == elig.OK:
            state, label = 'supported', check.get('reason') or 'Stated as supported'
        elif status == elig.FAIL:
            state, label = 'blocked', check.get('reason') or 'Ruled out by the posting'
        elif status == elig.REVIEW:
            state, label = 'unclear', check.get('reason') or 'Unclear'
        else:
            state, label = 'unknown', UNKNOWN_ASK
        fields[key] = {
            'state': state, 'label': label,
            'evidence': evidence[:300] if evidence else None,
            'source': url if evidence else None,
        }
    secondary = []
    if job.h1b_lca_count:
        secondary.append(f'{job.h1b_lca_count} past H-1B LCA filings by this employer '
                         '(history only; not this requisition)')
    if job.is_everify:
        secondary.append('Possible name match on the USCIS E-Verify list — verify')
    fields['secondary_signals'] = secondary
    return fields


def screen(job, verdict, group, duties, now, requirement=None):
    """The first exclusion reason that applies, or None."""
    lifecycle = (job.live_lifecycle_status(now=now) or {}).get('status')
    link = (job.application_url_status or '').lower()
    if lifecycle == 'CLOSED' or link == 'dead' or _check(verdict, 'link').get('status') == elig.FAIL:
        return 'closed'
    if link == 'redirected':
        return 'link_generic'
    title = job.title or ''
    if (_INTERN.search(title) or (job.job_type or '').lower() in ('internship', 'part-time', 'co-op')
            or (job.seniority_level or '') == 'intern'
            or _check(verdict, 'full_time').get('status') == elig.FAIL):
        return 'not_full_time'
    if _SCHOOL_ONLY.search(title) and not re.search(r'northeastern|roux', title, re.I):
        return 'school_restricted'
    if _STAFFING.search(job.description or ''):
        return 'staffing_contract'
    if (requirement or {}).get('status') == exp.EXCLUDED:
        # A hard 2+ year minimum, whatever the title says (Junior,
        # Associate, Engineer I, MTS): out of the main shortlist, counted.
        return 'experience_minimum'
    if (_SENIOR.search(title) or _SENIOR_LEVEL.search(title)
            or (job.seniority_level or '') == 'senior'
            or (job.required_years or 0) > 3 or job.exp_hard_drop or job.role_blocked
            or _check(verdict, 'experience').get('status') == elig.FAIL):
        return 'senior'
    auth = _check(verdict, 'authorization')
    if auth.get('status') == elig.FAIL:
        reason = f"{auth.get('reason') or ''} {auth.get('matched_text') or ''}"
        if _HARD_BLOCK.search(reason):
            return 'citizenship_or_clearance'
        return 'future_sponsorship_refused'
    if (auth.get('status') == elig.REVIEW
            and 'unrestricted' in (auth.get('matched_text') or '').lower()
            and re.search(Config.AUTH_DURATION_SCOPE_PATTERN, auth.get('evidence') or '', re.I)):
        # "unrestricted U.S. work authorization at the time of hire and for
        # the duration of employment": an explicit restriction, quoted.
        return 'unrestricted_authorization'
    if elig.FAIL in (_check(verdict, 'opt').get('status'), _check(verdict, 'stem_opt').get('status')):
        return 'opt_excluded'
    if _check(verdict, 'timing').get('status') == elig.FAIL:
        return 'start_or_grad_conflict'
    if _check(verdict, 'degree').get('status') == elig.FAIL:
        return 'degree_mismatch'
    if _breakdown(job).get('us_eligible') is False or _check(verdict, 'location').get('status') == elig.FAIL:
        return 'non_us'
    if group is None or _check(verdict, 'role').get('status') == elig.FAIL:
        return 'off_target_role'
    if group == 'C' and len(duties) < Config.SHORTLIST_DUTY_MIN:
        return 'off_target_role'
    return None


def is_relay_link(job):
    """The apply link is a job board's or agency's page, not the employer's."""
    url = (job.application_url or job.job_url or '').lower()
    return any(marker in url for marker in getattr(Config, 'RELAY_APPLY_URL_MARKERS', ()))


def is_restricted(verdict):
    """A bare sponsorship refusal: kept, quoted, and shown apart (#40)."""
    auth = _check(verdict, 'authorization')
    return (auth.get('status') == elig.REVIEW and bool(auth.get('matched_text'))
            and _BARE_REFUSAL in (auth.get('reason') or ''))


#: The marker services/sponsorship puts on a refusal that does not rule out
#: OPT. "Sponsorship mentioned without a clear position" is not a refusal.
_BARE_REFUSAL = 'how OPT is treated is not stated'


# ---------------------------------------------------------------------------
# Scoring (ordering within the shortlist only)
# ---------------------------------------------------------------------------

def _seniority_score(required_years, early):
    if required_years is None:
        base = 70
    elif required_years <= 1:
        base = 100
    elif required_years <= 2:
        base = 85
    else:
        base = 55                       # >2 and <=3: a stretch
    return min(100, base + (15 if early else 0))


def _freshness_score(posted_hours, first_seen_hours):
    if posted_hours is None:
        return 45 if (first_seen_hours is not None and first_seen_hours <= 168) else 30
    for limit, score in ((24, 100), (72, 85), (168, 70), (336, 50)):
        if posted_hours <= limit:
            return score
    return 35


def score(job, verdict, group, duties, early, now, requirement=None):
    """``(score, components, confidence)``; components are 0-100 each."""
    match = _json(job.match_breakdown, {})
    skills = match.get('skills', 50) or 0
    responsibilities = match.get('responsibilities', 50) or 0
    role = match.get('role', 50) or 0
    group_score = {'A': 100, 'B': 90, 'C': 75}.get(group, 40)
    duty_evidence = min(100, 40 + 15 * len(duties))
    duties_component = (0.30 * skills + 0.25 * responsibilities + 0.15 * role
                        + 0.15 * group_score + 0.15 * duty_evidence)

    timing = _check(verdict, 'timing').get('status')
    timing_score = {elig.OK: 100, elig.REVIEW: 50}.get(timing, 60)
    seniority = _seniority_score(_required_years(job, requirement), early)
    # Preferred years are a ranking signal only, never a screen.
    preferred = (requirement or {}).get('preferred_years') or 0
    seniority -= 10 if preferred >= 3 else 5 if preferred >= 2 else 0
    timing_component = 0.5 * timing_score + 0.5 * max(0, seniority)

    auth = authorization_fields(job, verdict)
    states = {auth[k]['state'] for k in ('initial_opt', 'stem_opt', 'future_sponsorship')}
    if 'unclear' in states or 'not_offered' in states:
        auth_component = 35
    elif auth['future_sponsorship']['state'] == 'supported':
        auth_component = 100
    elif auth['initial_opt']['state'] == 'supported':
        auth_component = 80
    else:
        # Employer history (LCA filings, E-Verify list) is shown, never scored:
        # a role is not presumed to sponsor from company-level history.
        auth_component = 60

    posted_hours = _hours_since(job.date_posted, now)
    first_seen_hours = _hours_since(job.first_seen or job.date_scraped, now)
    freshness_component = _freshness_score(posted_hours, first_seen_hours)
    link = (job.application_url_status or '').lower()
    destination = apply_link.summary(job)
    if not destination['verified']:
        freshness_component -= 15 if link in ('blocked',) else 10
    freshness_component = max(0, freshness_component)

    text = _text_signals(job.title or '', job.description or '')['text']
    location_score = (100 if preferred_location(job.location)
                      else 90 if (job.remote_type or '') == 'remote'
                      else 80 if hub_metro(job.location) else 70)
    preference_component = 0.6 * location_score + 0.4 * (100 if interest_industry(job, text) else 60)

    components = {
        'duties': round(duties_component, 1),
        'timing': round(timing_component, 1),
        'authorization': round(auth_component, 1),
        'freshness': round(freshness_component, 1),
        'preference': round(preference_component, 1),
    }
    weights = Config.SHORTLIST_WEIGHTS
    raw = sum(components[k] * weights[k] for k in weights)

    assessed = (_breakdown(job).get('confident') is True
                and not _breakdown(job).get('preview_only')
                and len(text) >= Config.MIN_DESCRIPTION_CHARS)
    verified = destination['verified']
    confidence = 'high' if assessed and verified else 'medium' if assessed or verified else 'low'
    penalty = {'high': 0, 'medium': 3, 'low': 6}[confidence]
    return round(raw - penalty, 1), components, confidence


# ---------------------------------------------------------------------------
# Presentation
# ---------------------------------------------------------------------------

def _evidence_kind(skill):
    evidence = getattr(Config, 'PROFILE_SKILL_EVIDENCE', {}) or {}
    for name, kind in evidence.items():
        if name.lower() == (skill or '').lower():
            return kind
    return None


def _experience_for(skill):
    """Short name of the first stated experience that used ``skill``."""
    for item in getattr(Config, 'EXPERIENCE', []) or []:
        used = [x.lower() for x in item.get('skills_used') or []]
        if (skill or '').lower() in used:
            company = (item.get('company') or '').split(',')[0]
            kind = item.get('employment_type') or ''
            return f'{company} {kind}'.strip()
    return None


def why_it_fits(job, group, duties, skills=None):
    """One sentence tying the posting to the user's actual experience.

    Each matched skill is credited to the experience that used it
    (``Config.EXPERIENCE``); project and stated skills are named as such and
    never presented as professional experience (#41).
    """
    sentence = _why_from_matrix(job, group, duties)
    if skills:
        sentence += ' Posting asks for: ' + ', '.join(skills) + '.'
    return sentence


def _why_from_matrix(job, group, duties):
    matrix = _json(job.skill_gap_matrix, [])
    matched = [row.get('skill') for row in matrix
               if isinstance(row, dict) and row.get('status') == 'MATCHED' and row.get('skill')]
    by_experience, project = {}, []
    for skill in matched:
        kind = _evidence_kind(skill)
        where = _experience_for(skill) if kind == 'professional' else None
        if where:
            by_experience.setdefault(where, []).append(skill)
        elif kind == 'project':
            project.append(skill)
    if by_experience:
        parts = [f"{', '.join(skills[:4])} ({where})"
                 for where, skills in list(by_experience.items())[:2]]
        sentence = 'Asks for ' + ' and '.join(parts) + ' - work you have done'
        if project:
            sentence += f"; {', '.join(project[:2])} only from your projects"
        return sentence + '.'
    if project:
        return (f"Asks for {', '.join(project[:3])}, which you have used in projects "
                f"(not professionally).")
    if duties:
        return (f"Duties mention {', '.join(duties[:4])}, close to your SQL Server / SSIS / "
                f"Python data work; requirements were not matched skill by skill.")
    return ('Title is a target role, but the posting text was too thin to match '
            'against your experience.')


def issues(job, verdict, auth, confidence, now, requirement=None, destination=None):
    """Remaining issues, most important first."""
    out = []
    req = requirement or {}
    if req.get('status') in (exp.REVIEW, exp.EXCEPTION, exp.UNVERIFIED, exp.EXCLUDED):
        out.append(f"{req['label']}: {req['reason']}")
    future = auth['future_sponsorship']
    if is_restricted(verdict):
        out.append(f'Says "{future["evidence"]}" — OPT treatment not stated; ask before applying')
    if auth['initial_opt']['state'] == 'unclear':
        out.append(f"OPT: {auth['initial_opt']['label']}")
    if future['state'] == 'unknown':
        out.append(f'Sponsorship after OPT: {UNKNOWN_ASK}')
    if _check(verdict, 'timing').get('status') != elig.OK:
        out.append(CONFIRM_START)
    if not req.get('status') and (job.required_years or 0) > 2:
        out.append(f'Asks for {job.required_years:g} years — a stretch unless internships '
                   'or equivalent experience count')
    destination = destination or apply_link.summary(job)
    if not destination['verified']:
        if is_relay_link(job):
            out.append('Employer application link unverified — the source listing is kept '
                       'for review')
        else:
            out.append(f"Employer application not verified ({destination['status_label']})")
    if is_undisclosed_company(job.company):
        out.append('Employer not disclosed by the source')
    if confidence == 'low' or _breakdown(job).get('preview_only'):
        out.append("Only a preview of the posting has been read")
    closing = _utc(job.closing_date)
    if closing and closing > now:
        out.append(f'Applications close {closing.date().isoformat()}')
    return out


def action_for(job, verdict, auth, components, confidence, requirement=None, destination=None):
    status = (requirement or {}).get('status')
    if status in (exp.REVIEW, exp.EXCEPTION):
        return REVIEW_EXPERIENCE
    if (not status and (job.required_years or 0) > 2) or components['duties'] < 55:
        return STRETCH
    destination = destination or apply_link.summary(job)
    if (is_restricted(verdict) or auth['initial_opt']['state'] == 'unclear'
            or not destination['verified'] or status == exp.UNVERIFIED
            or is_undisclosed_company(job.company) or confidence == 'low'):
        return CONFIRM
    return APPLY_NOW


#: Where a posting date came from, in words. A relayed date is labelled as
#: the relay's, never as the employer's (#32, #38).
_ORIGIN_LABELS = {
    'feed': 'source feed date',
    'greenhouse_first_published': 'employer ATS: first published',
    'lever_first_published': 'employer ATS: created',
    'ashby_first_published': 'employer ATS: published',
    'smartrecruiters_first_published': 'employer ATS: released',
    'workday_first_published': 'employer ATS: start date',
    'oracle_first_published': 'employer ATS: posted',
    'freehire_posted': 'relayed by Freehire',
    'foorilla_published': 'published date on Foorilla',
}


def _short(text, limit=140):
    """A display-length location: some postings list every state."""
    text = (text or '').strip()
    return text if len(text) <= limit else text[:limit].rsplit(';', 1)[0].rstrip() + ' …'


def _dates(job, now):
    posted = _utc(job.date_posted)
    first_seen = _utc(job.first_seen or job.date_scraped)
    if posted:
        origin = _ORIGIN_LABELS.get(job.date_posted_origin or 'feed',
                                    job.date_posted_origin or 'source date')
        label = f'Posted {posted.date().isoformat()} ({origin})'
    else:
        label = (f'Posting date unknown — first seen by us {first_seen.date().isoformat()}'
                 if first_seen else 'Posting date unknown')
    checked = _utc(job.application_url_checked_at)
    verified = _utc(job.last_verified_at)
    return {
        'date_posted': _iso(posted),
        'date_posted_origin': job.date_posted_origin if posted else 'unknown',
        'first_seen': _iso(first_seen),
        'posted_label': label,
        'last_checked': _iso(checked),
        'last_verified': _iso(verified) if (job.application_url_status or '') == 'verified' else None,
        'application_deadline': _iso(job.closing_date),
    }


def entry(job, verdict, group, duties, early, now, window=None, facts=None, timing=None,
          category=None, category_reasons=None, skills=None, requirement=None):
    requirement = requirement if requirement is not None else requirement_for(job)
    destination = apply_link.summary(job)
    value, components, confidence = score(job, verdict, group, duties, early, now, requirement)
    auth = authorization_fields(job, verdict)
    found = issues(job, verdict, auth, confidence, now, requirement, destination)
    first_seen_hours = _hours_since(job.first_seen or job.date_scraped, now)
    facts = facts if facts is not None else facts_for(job)
    timing = timing or timing_evidence(facts)
    degree = pf.degree_fit(facts)
    return {
        'category': category,
        # primary | restricted | conflict | applied | other (build_shortlist).
        'placement': None,
        'category_label': CATEGORY_LABELS.get(category),
        'category_reasons': [r for r in (category_reasons or []) if r],
        'timing': timing,
        'degree_fit': {'state': degree[0], 'reason': degree[1], 'evidence': degree[2]},
        'arrangement': arrangement_summary(job, facts),
        'core_skills': skills or [],
        'apply_link_kind': ('employer' if destination['verified'] or not is_relay_link(job)
                            else 'relay'),
        'apply': destination,
        'experience': experience_block(requirement),
        'changes': [],
        'id': job.id,
        'company': job.company,
        'title': job.title,
        'location': _short(job.location),
        'work_arrangement': job.remote_type if job.remote_type not in (None, 'unknown') else None,
        'employment_type': job.job_type,
        'requisition_id': job.requisition_id,
        'apply_url': job.application_url or job.job_url,
        'link_status': job.application_url_status or 'unknown',
        'dates': _dates(job, now),
        'window': window,
        'is_new_find': (first_seen_hours is not None
                        and first_seen_hours <= Config.SHORTLIST_NEW_FIND_HOURS),
        'title_group': group,
        'duty_signals': duties,
        'early_career_signals': early,
        'required_years': job.required_years,
        'start_or_cohort': _check(verdict, 'timing').get('reason'),
        'degree': _check(verdict, 'degree').get('reason'),
        'work_authorization': auth,
        'why': why_it_fits(job, group, duties, skills),
        'main_issue': found[0] if found else None,
        'issues': found,
        'action': action_for(job, verdict, auth, components, confidence, requirement,
                             destination),
        'score': value,
        'components': components,
        'confidence': confidence,
        'is_saved': bool(job.is_favorite),
        'is_applied': bool(job.is_applied),
        'application_status': job.application_status,
        'hub_metro': hub_metro(job.location),
    }


# ---------------------------------------------------------------------------
# Building the shortlist
# ---------------------------------------------------------------------------

def _pool(Job, now):
    """Rows the shortlist can draw on, descriptions deferred.

    Posted (or, undated, first seen) inside the cohort look-back; not hidden,
    dismissed or archived as a duplicate. Lifecycle and links are screened per
    row so each exclusion can be counted under its reason.
    """
    from sqlalchemy import and_, or_
    from sqlalchemy.orm import defer

    cutoff = now - timedelta(days=Config.SHORTLIST_COHORT_LOOKBACK_DAYS)
    applied = or_(Job.is_applied.is_(True),
                  Job.application_status.notin_(('not_applied', 'saved')))
    # A verified posting that names a 2027 cohort stays visible however old
    # it is; everything else is drawn from the look-back window.
    verified_2027 = and_(Job.application_url_status == 'verified',
                         or_(Job.title.like('%2027%'), Job.description.like('%2027%')))
    return (Job.query.options(defer(Job.description))
            .filter(Job.is_hidden.is_(False),
                    Job.is_not_interested.isnot(True),
                    Job.duplicate_of_id.is_(None),
                    or_(Job.date_posted >= cutoff,
                        and_(Job.date_posted.is_(None), Job.first_seen >= cutoff),
                        verified_2027, applied))
            .all())


def _ids_mentioning_2027(Job, rows):
    """Ids of pool rows whose title or description names 2027, in one query
    rather than one deferred-description load per row."""
    ids = [job.id for job in rows if job.id is not None]
    found = set()
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        found.update(row[0] for row in Job.query.with_entities(Job.id).filter(
            Job.id.in_(chunk),
            (Job.title.like('%2027%')) | (Job.description.like('%2027%'))).all())
    return found


def _is_applied(job):
    return bool(job.is_applied) or (job.application_status or 'not_applied') not in ('not_applied', 'saved')


def _attach_changes(items):
    """Recent material changes per job, and the open alerts on applied jobs."""
    try:
        from backend.models import JobChange
    except Exception:                       # no app / model: nothing to attach
        return []
    ids = [e['id'] for e in items if e.get('id')]
    by_job = {}
    for i in range(0, len(ids), 900):
        for change in (JobChange.query.filter(JobChange.job_id.in_(ids[i:i + 900]))
                       .order_by(JobChange.detected_at.desc()).all()):
            by_job.setdefault(change.job_id, []).append(change.to_dict())
    for item in items:
        item['changes'] = by_job.get(item['id'], [])[:5]
    return by_job


def change_alerts(limit=20):
    """Unacknowledged changes on jobs the user applied to, newest first."""
    try:
        from backend.models import Job, JobChange
        rows = (JobChange.query.filter(JobChange.affects_application.is_(True),
                                       JobChange.acknowledged_at.is_(None))
                .order_by(JobChange.detected_at.desc()).limit(limit).all())
    except Exception:
        return []
    out = []
    for change in rows:
        job = Job.query.session.get(Job, change.job_id)
        if job is None:
            continue
        data = change.to_dict()
        data.update({'title': job.title, 'company': job.company,
                     'application_status': job.application_status,
                     'apply_url': job.application_url or job.job_url})
        out.append(data)
    return out


def build_shortlist(Job, now=None, size=None, last_refresh=None, rows=None):
    """The shortlist payload. Read-only. ``rows`` overrides the pool query
    (tests, and callers that already hold the rows).

    Order of decisions, per job: the screen (closed, not full-time, senior,
    off-target ... counted under its reason), then the cohort class
    (``classify``: eligibility conflicts first, then confirmed / likely /
    early-career), and only then fit and freshness (``score``) within a class.
    """
    now = _utc(now) or datetime.now(timezone.utc)
    size = size or Config.SHORTLIST_SIZE
    windows = Config.SHORTLIST_WINDOWS_HOURS
    week = windows[-1]

    excluded = {key: 0 for key in EXCLUSION_LABELS}
    excluded_examples = {key: [] for key in EXCLUSION_LABELS}
    groups = {CONFIRMED: [], LIKELY: [], EARLY: [], CONFLICT: []}
    restricted, applied, other = [], [], []
    screened = 0
    from_pool = rows is None
    rows = _pool(Job, now) if from_pool else list(rows)
    mentions_2027 = _ids_mentioning_2027(Job, rows) if from_pool else None
    for job in rows:
        posted_hours = _hours_since(job.date_posted, now)
        first_seen_hours = _hours_since(job.first_seen or job.date_scraped, now)
        recent = (posted_hours is not None and posted_hours <= week) or (
            posted_hours is None and first_seen_hours is not None and first_seen_hours <= week)
        is_applied = _is_applied(job)
        if not recent and not is_applied:
            names_2027 = (job.id in mentions_2027 if mentions_2027 is not None
                          else '2027' in f'{job.title or ""} {job.description or ""}')
            if not names_2027:
                continue                # outside every section; not screened
        verdict = job.eligibility()
        screened += 1
        signals = _text_signals(job.title or '', job.description or '')
        group = title_group(job.title)
        duties = list(signals['duties'])
        requirement = requirement_for(job)
        reason = screen(job, verdict, group, duties, now, requirement)
        facts = facts_for(job)
        timing = timing_evidence(facts)
        skills = list(signals['skills'])
        early = list(signals['early'])
        title_early = signals['title_early']
        text_early = signals['text_early']
        category, reasons = classify(job, facts, verdict, timing, title_early, text_early, skills,
                                     requirement)
        if reason in CONFLICT_REASONS and group is not None:
            # An explicit requirement the candidate does not meet, on a
            # target role: shown as a conflict with its quote, not hidden.
            if category != CONFLICT:
                category, reasons = CONFLICT, [EXCLUSION_LABELS[reason]] + reasons
            reason = None
        if not recent and category not in (CONFIRMED, LIKELY) and not is_applied:
            continue                    # only cohort matches outlive the window
        if reason and not is_applied:
            excluded[reason] += 1
            if len(excluded_examples[reason]) < 3:
                excluded_examples[reason].append(f'{job.title} — {job.company}')
            continue
        if not recent:
            window = None
        elif posted_hours is None:
            window = 'undated_7d'
        else:
            window = next(f'{w}h' for w in windows if posted_hours <= w)
        item = entry(job, verdict, group, duties, early, now, window=window, facts=facts,
                     timing=timing, category=category, category_reasons=reasons, skills=skills,
                     requirement=requirement)
        # Where the card sits decides whether it gets the prominent employer
        # button: only the primary list is "eligible" (user brief).
        if is_applied:
            # Applied jobs always stay visible, with any conflict flagged.
            if reason:
                item['category_reasons'].insert(0, EXCLUSION_LABELS[reason])
            item['placement'] = 'applied'
            applied.append(item)
        elif category == CONFLICT:
            item['placement'] = 'conflict'
            if item['action'] == APPLY_NOW:
                item['action'] = CONFIRM
            groups[CONFLICT].append(item)
        elif is_restricted(verdict):
            item['placement'] = 'restricted'
            restricted.append(item)
        elif category in (CONFIRMED, LIKELY):
            # A cohort match stays on the list after it ages out of the 7-day
            # window; a confirmed one regardless of score.
            if category == CONFIRMED or item['score'] >= Config.SHORTLIST_MIN_SCORE:
                item['placement'] = 'primary'
                groups[category].append(item)
        elif item['score'] >= Config.SHORTLIST_MIN_SCORE:
            item['placement'] = 'primary' if category == EARLY else 'other'
            (groups[EARLY] if category == EARLY else other).append(item)

    for name in (CONFIRMED, LIKELY, CONFLICT):
        groups[name].sort(key=lambda e: -e['score'])
        groups[name] = groups[name][:size]
    ranked = sorted(groups[EARLY], key=lambda e: -e['score'])
    early_picked = []
    # 24 hours first, then widen to 72 hours and 7 days for quality; an
    # undated posting is only ever considered at the 7-day step.
    steps = [f'{w}h' for w in windows]
    for i, step in enumerate(steps):
        allowed = set(steps[:i + 1]) | ({'undated_7d'} if step == steps[-1] else set())
        for item in ranked:
            if len(early_picked) >= size:
                break
            if item['window'] in allowed and item not in early_picked:
                early_picked.append(item)
    early_picked = _ensure_hub(early_picked, ranked, size)
    early_picked.sort(key=lambda e: -e['score'])
    groups[EARLY] = early_picked
    picked = groups[CONFIRMED] + groups[LIKELY] + groups[EARLY]

    # A bare refusal can still be the best lead of the day; it is labelled,
    # never promoted into the primary list.
    restricted.sort(key=lambda e: (_CATEGORY_RANK.get(e['category'], 3), -e['score']))
    applied.sort(key=lambda e: (e['category'] != CONFLICT, -e['score']))
    other.sort(key=lambda e: -e['score'])
    shown = picked + groups[CONFLICT] + restricted[:size] + applied[:size] + other[:size]
    _attach_changes(shown)
    cohort = [e for e in picked if e['window'] is None]

    actions = {a: sum(1 for e in picked if e['action'] == a) for a in ACTIONS}
    return {
        'generated_at': now.isoformat(),
        'as_of': _iso(last_refresh),
        'weights': dict(Config.SHORTLIST_WEIGHTS),
        'windows_hours': list(windows),
        'category_labels': dict(CATEGORY_LABELS),
        'groups': {name: groups[name] for name in (CONFIRMED, LIKELY, EARLY, CONFLICT)},
        # The primary list (confirmed, likely, early-career) split by whether
        # we first saw it in the last SHORTLIST_NEW_FIND_HOURS.
        'new_finds': [e for e in picked if e['is_new_find']],
        'known': [e for e in picked if not e['is_new_find']],
        'restricted_leads': restricted[:size],
        'cohort_2027': cohort,
        'already_applied': applied[:size],
        'other_roles': other[:size],
        'change_alerts': change_alerts(),
        'counts': {
            'pool': len(rows),
            'screened': screened,
            'shortlisted': len(picked),
            'qualified': len(picked),
            'by_category': {name: len(groups[name]) for name in groups},
            'restricted_leads': len(restricted),
            'cohort_2027': len(cohort),
            'already_applied': len(applied),
            'other_roles': len(other),
            'excluded': {k: v for k, v in excluded.items() if v},
            'excluded_total': sum(excluded.values()),
            'by_window': {w: sum(1 for e in picked if e['window'] == w)
                          for w in steps + ['undated_7d']},
            'actions': actions,
            'links_verified': sum(1 for e in picked if e['link_status'] == 'verified'),
            'employer_links_verified': sum(1 for e in picked if e['apply']['verified']),
        },
        'excluded_labels': {k: EXCLUSION_LABELS[k] for k, v in excluded.items() if v},
        'excluded_examples': {k: v for k, v in excluded_examples.items() if v},
    }


def _ensure_hub(picked, ranked, size):
    """Keep one strong major-tech-hub opportunity in view when one exists."""
    if any(e['hub_metro'] for e in picked):
        return picked
    hub = next((e for e in ranked if e['hub_metro'] and e not in picked
                and e['score'] >= Config.SHORTLIST_STRONG_SCORE), None)
    if hub is None:
        return picked
    if len(picked) >= size:
        picked = picked[:size - 1]
    return picked + [hub]


def shortlist_candidate_ids(Job, limit=None, now=None):
    """Jobs most likely to make the shortlist whose links need a check —
    what the post-scrape verifier spends its budget on first."""
    from services.freshness import needs_reverification

    data = build_shortlist(Job, now=now, size=max(Config.SHORTLIST_SIZE, (limit or 0)))
    pool = (data['new_finds'] + data['known'] + data['restricted_leads']
            + data['already_applied'])
    ids = []
    for item in pool:
        job = Job.query.get(item['id'])
        status = (job.application_url_status or 'unknown').lower()
        if status == 'dead' or not (job.application_url or job.job_url):
            continue
        if status == 'verified' and not needs_reverification(job.last_verified_at, now=now):
            continue
        ids.append(job.id)
    return ids[:limit] if limit else ids
