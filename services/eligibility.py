"""Application eligibility gate: hard failures vs. things still unknown.

The scores answer "how good a target is this?". This module answers a
different question — "is there anything we *know* rules it out, or anything
we do not yet know that must be checked before applying?" — and the answer
gates the band and the Apply button, never the numbers.

Three outcomes:

* ``failed`` — the posting itself rules the candidate out: a citizenship,
  clearance or export-control requirement, a sponsorship refusal scoped to
  "now or in the future", an explicit OPT / STEM OPT refusal, a stated start
  before ``Config.EARLIEST_START_DATE``, an explicitly non-full-time role, a closed posting, or
  the existing experience/role hard drop. Overrides every score and band.
* ``needs_review`` — something material is unknown or ambiguous: sponsorship
  not stated, a bare "we do not sponsor" that says nothing about OPT,
  "work in the U.S. without restrictions", no graduation window
  or start date, required experience the profile cannot be checked against,
  full-time not stated, an unverified or job-board link. Held at REVIEW with
  Apply disabled until someone looks.
* ``ready`` — every check is positively satisfied by evidence.

Unknown is never promoted to "ok". Work authorization is three separate
checks, because they are three separate facts:

* ``authorization`` — will the employer sponsor (now or later)? Only an
  explicit statement counts. "Open to OPT" is not a sponsorship promise.
* ``opt`` — does the posting accept candidates working on (post-completion)
  OPT?
* ``stem_opt`` — the 24-month extension needs an E-Verify employer that
  will complete Form I-983. E-Verify is tracked here and only here; it is
  never sponsorship evidence. Past H-1B filings are not consulted.

An explicit refusal in any of them fails; silence or ambiguity is review.
"""

import re
from datetime import date

from config.settings import Config
from services.text_utils import clean_html, find_evidence, sentences

READY, NEEDS_REVIEW, FAILED = 'ready', 'needs_review', 'failed'
OK, UNKNOWN, REVIEW, FAIL = 'ok', 'unknown', 'review', 'fail'

_MONTHS = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6, 'jul': 7,
    'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}
#: Season -> the month a start in that season would begin.
_SEASON_START = {'spring': 3, 'summer': 6, 'fall': 9, 'autumn': 9, 'winter': 12}

_DATE = (r'(?:(?P<mm>\d{1,2})/(?P<dd>\d{1,2})/(?P<y1>20\d\d)'
         r'|(?:(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?'
         r'(?:\s+\d{1,2}(?:st|nd|rd|th)?,?)?\s+'
         r'|(?P<season>spring|summer|fall|autumn|winter)\s+(?:of\s+)?)?(?P<y2>20\d\d))')
_DATE_RE = re.compile(_DATE, re.I)

#: A stated start. "intends to fill this position by" is Mastercard's wording.
_START_CUE = re.compile(
    r'\b(?:(?:program(?:me)?\s+)?start(?:ing)?\s+date|start(?:s|ing)?\s+(?:in|on|from)|'
    r'begin(?:s|ning)?\s+(?:in|on)|anticipated start|expected start|'
    r'intends?\s+to\s+fill\s+(?:this|the)\s+(?:position|role)\s+by|'
    r'join(?:ing)?\s+us\s+(?:in|on))\b\s*[:\-]?\s*',
    re.I)
_GRAD_CUE = re.compile(
    r'\b(?:graduat\w*|class\s+of|degree\s+(?:completion|conferral)|final[\s\-]year|'
    r'completed?\s+(?:all\s+)?(?:the\s+)?(?:requirements\s+of\s+)?(?:your\s+)?'
    r'(?:studies|degree|course))\b',
    re.I)
#: Words allowed between a start cue and its date: "start on Monday, January
#: 25th, 2027" (Lowe's). Anything else means the date belongs to another
#: sentence — "prorated based on start date ... 2022" is not a start.
_START_FILLER = re.compile(
    r'(?:(?:is|will\s+be|of|on|in|by|:|-)\s*|'
    r'(?:monday|tuesday|wednesday|thursday|friday|saturday|sunday),?\s*){0,3}',
    re.I)
_IMMEDIATE = re.compile(r'\b(?:immediate(?:ly)?\s+start|start\s+immediately|asap start)\b', re.I)
_NEW_GRAD_LABEL = re.compile(r'\b(?:new\s+(?:college\s+)?grad(?:uate)?|university\s+grad(?:uate)?|'
                             r'recent\s+grad(?:uate)?|early[\s\-]career)\b', re.I)

#: Employment wording in a title: "(Contract)", "- Contract", "Contractor",
#: "Part-time", "Temporary". Not "Contract Operations" or "Contract
#: Manager" (Palantir), where the word names the work, not the terms.
_NOT_FULL_TIME_TITLE = re.compile(
    r'\([^)]*\b(?:contract|temp)\b[^)]*\)|[-\u2013|,]\s*contract\s*$|'
    r'\b(?:contractor|part[\s\-]?time|temporary|seasonal|intern(?:ship)?|co[\s\-]?op)\b',
    re.I)
_TYPE_FIELD = re.compile(
    r'\b(?:(?:employment|job|time|worker|position|employee)\s+type|(?:work\s+)?schedule)\s*[:\-]?\s*'
    r'(?P<value>full[\s\-]?time|part[\s\-]?time|contract\w*|temporary|temp|intern\w*|regular)\b',
    re.I)
_FULL_TIME_PHRASE = re.compile(
    r'\bfull[\s\-]?time\s+(?:position|role|employee|employment|opportunity|job|hire|'
    r'salaried|permanent|exempt)\b|\b(?:this|a|is)\s+(?:is\s+)?(?:a\s+)?full[\s\-]?time\b',
    re.I)
#: A stated fraction of a full-time appointment: "FTE%: 15", "FTE: 0.5",
#: "50% FTE" (UCSF publishes it only in Oracle's requisition fields).
_FTE_FIELD = re.compile(
    r'\bFTE\s*%?\s*[:\-]?\s*(?P<pct>\d{1,3}(?:\.\d+)?)\s*%?(?!\d)|\b(?P<pct2>\d{1,3})\s*%\s*FTE\b')
#: A fixed-term appointment is full-time work with an end date, which the
#: user's "full-time role" may or may not mean: a question, not a failure.
_FIXED_TERM = re.compile(
    r'\blimited(?:[\s\-]term)?\s+(?:appointment|appt)\b|'
    r'\bfixed[\s\-]term\s+(?:position|role|contract|appointment)\b|'
    r'\b\d{1,2}[\s\-]month\s+(?:limited|fixed[\s\-]term|term)\b', re.I)
#: "benefits for full time and part time positions" says nothing about this role.
_FULL_AND_PART = re.compile(
    r'full[\s\-]?time\s*(?:and|or|/|&)\s*part[\s\-]?time|part[\s\-]?time\s*(?:and|or|/|&)\s*full[\s\-]?time',
    re.I)
#: Sources whose own listing states full-time. SimplifyJobs' new-grad list is
#: a full-time list by construction; its intern list is a separate source.
FULL_TIME_FEEDS = ('github_newgrad',)

#: OPT / CPT / F-1 / STEM OPT, but not "opt in", "opt out" or "opted".
_OPT_TOKEN = r'(?:stem[\s\-]?opt|opt(?![\s\-]*(?:in|out|ed)\b)|cpt|f[\s\-]?1(?:\s+visa)?)'
#: Regular OPT only. A STEM OPT refusal is the stem_opt check's finding and
#: says nothing about post-completion OPT.
_REGULAR_OPT_TOKEN = (r'(?:(?<!stem\s)(?<!stem-)(?<!stem)opt(?![\s\-]*(?:in|out|ed)\b)'
                      r'|cpt|f[\s\-]?1(?:\s+visa)?)')
_OPT_REFUSAL = re.compile(
    r'(?:\b(?:do|does|will|can|could|are|is)\s*(?:not|n\'t)|\bcannot|\b(?:unable|not\s+able)\s+to)\s+'
    r'(?:be\s+able\s+to\s+)?(?:accept|support|consider|hire|employ|sponsor)\b[^.]{0,40}?\b'
    + _REGULAR_OPT_TOKEN + r'\b'
    r'|\b' + _REGULAR_OPT_TOKEN + r'\b[^.]{0,40}?\b(?:is|are)\s+not\s+(?:eligible|accepted|supported|considered)\b',
    re.I)
_OPT_ACCEPT = re.compile(
    r'\bopen\s+to\s+(?:candidates\s+on\s+)?' + _REGULAR_OPT_TOKEN + r'\b'
    r'|\b(?:accept|accepts|accepting|welcome|welcomes|support|supports|supporting)\s+'
    r'(?:candidates\s+on\s+|applicants\s+on\s+)?' + _REGULAR_OPT_TOKEN + r'\b'
    r'|\b' + _REGULAR_OPT_TOKEN + r'\b(?:\s*(?:/|and|or|,)\s*' + _REGULAR_OPT_TOKEN + r'\b)*\s+'
    r'(?:candidates|students|holders|applicants)?\s*(?:are\s+)?(?:welcome|accepted|eligible|encouraged)\b',
    re.I)
#: A bare mention, upper-case only — "opt" in running text is the verb.
_OPT_MENTION = re.compile(r'(?<!STEM )(?<!STEM-)\b(?:OPT|CPT|F-1)\b')
#: "do not support OPT" — an acceptance phrase behind a negation.
_NEGATED_BEFORE = re.compile(r'\b(?:not|never|cannot|unable|no)\b|n\'t\b', re.I)

_STEM_REFUSAL = re.compile(
    r'(?:\b(?:do|does|will|can|could|are|is)\s*(?:not|n\'t)|\bcannot|\b(?:unable|not\s+able)\s+to)\s+'
    r'(?:be\s+able\s+to\s+)?(?:support|accept|sponsor|complete|sign|provide|participate\s+in)\b[^.]{0,80}?'
    r'(?:\bstem[\s\-]?opt\b|\bi[\s\-]?983\b)',
    re.I)
_STEM_SUPPORT = re.compile(
    r'\b(?:support|supports|supporting|sponsor|sponsors|accept|accepts)\s+(?:the\s+)?'
    r'stem[\s\-]?opt(?:\s+extensions?)?\b',
    re.I)
_I983 = re.compile(r'\b(?:form\s+)?i[\s\-]?983\b', re.I)
#: The employer saying it will do the I-983, not just naming the form.
_I983_YES = re.compile(
    r'\b(?:will|can|does|do|to)\s+(?:complete|sign|support|provide|prepare|execute)\w*\s+'
    r'(?:the\s+|an?\s+)?(?:form\s+)?i[\s\-]?983\b'
    r'|\b(?:form\s+)?i[\s\-]?983\b[^.]{0,30}?\b(?:will\s+be|is)\s+(?:completed|signed|supported|provided)\b',
    re.I)
_EVERIFY_YES = re.compile(
    r'\b(?:participates?|participating|enrolled|registered)\s+in\s+(?:the\s+)?(?:u\.?s\.?\s+)?'
    r'e-?\s?verify\b|\be-?\s?verify\s+(?:employer|participant|company)\b',
    re.I)
_EVERIFY_NO = re.compile(
    r'\b(?:not|no\s+longer)\s+(?:an?\s+)?(?:participat\w*\s+in\s+|enrolled\s+in\s+)?'
    r'(?:the\s+)?e-?\s?verify\b|\b(?:(?:does|do|will)\s*(?:not|n\'t)|cannot|unable\s+to)\s+'
    r'(?:participate|use|enroll|register)\s+in\s+(?:the\s+)?e-?\s?verify\b',
    re.I)

#: The questions to put to the employer when a STEM OPT item is unknown.
Q_EVERIFY = 'Does the employer participate in E-Verify?'
Q_I983 = 'Will the employer complete Form I-983 (the STEM OPT training plan)?'
Q_SPONSOR = 'Will the employer sponsor an H-1B (or other work visa) after OPT?'
Q_OPT = 'Does the employer hire candidates on post-completion OPT?'

_BACHELOR_STUDENT = re.compile(
    r'\bcurrently\s+(?:pursuing|enrolled\s+in)\s+(?:a\s+|an\s+)?bachelor', re.I)
_BACHELOR_TRACK_TITLE = re.compile(r'\(\s*bachelor\'?s?\b|\bbachelor\'?s?\s*[-–]\s', re.I)


def graduation_date():
    """The candidate's expected graduation date, from ``Config.EDUCATION``."""
    for entry in getattr(Config, 'EDUCATION', []) or []:
        if entry.get('is_current') and entry.get('end_date'):
            try:
                return date.fromisoformat(str(entry['end_date'])[:10])
            except ValueError:
                return None
    return None


def earliest_start_date():
    """The earliest full-time start, from ``Config.EARLIEST_START_DATE``."""
    try:
        return date.fromisoformat(str(getattr(Config, 'EARLIEST_START_DATE', '') or '')[:10])
    except ValueError:
        return None


def _parse_date(match):
    """``(year, month, day)`` with month/day ``None`` when not stated."""
    if match.group('y1'):
        return int(match.group('y1')), int(match.group('mm')), int(match.group('dd'))
    year = int(match.group('y2'))
    if match.group('mon'):
        return year, _MONTHS[match.group('mon')[:3].lower()], None
    if match.group('season'):
        return year, _SEASON_START[match.group('season').lower()], None
    return year, None, None


def _before(parsed, grad):
    """True / False / None (cannot tell) — is ``parsed`` before ``grad``?"""
    year, month, day = parsed
    if month is None:
        if year < grad.year:
            return True
        if year > grad.year:
            return False
        return None
    if day is not None:
        return date(year, month, day) < grad
    return (year, month) < (grad.year, grad.month)


def _timing_from_facts(facts, grad, floor):
    """The timing verdict from ``services.posting_facts``, or None when the
    posting states neither a graduation window nor a start the extractor read.

    A start before the earliest start date, or a graduation window that
    closes before graduation ("December 2026 Grads"), is a failure; a later
    cohort or a year-only label is a question, never a failure.
    """
    from services import posting_facts as pf
    start = pf.start_fit(facts, (floor.year, floor.month))
    window = pf.graduation_fit(facts, (grad.year, grad.month))
    if start and start[0] == 'conflict':
        return _check(FAIL, start[1], start[2])
    if window and window[0] == 'earlier':
        precise = any(w['precision'] != 'year'
                      for w in facts['graduation_window']['windows'])
        return _check(FAIL if precise else UNKNOWN, window[1], window[2])
    if window and window[0] == 'includes':
        reason = window[1]
        if start and start[0] == 'supports':
            reason += '; ' + start[1][0].lower() + start[1][1:]
        return _check(OK, reason, window[2])
    if start and start[0] == 'supports':
        return _check(OK, start[1], start[2])
    if window:
        return _check(UNKNOWN, window[1], window[2])
    if start:
        return _check(UNKNOWN, start[1], start[2])
    return None


def assess_timing(text, grad=None, facts=None):
    """Graduation window against graduation; a stated start against the
    earliest date the candidate can start (never before graduation)."""
    grad = grad or graduation_date()
    if grad is None:
        return _check(UNKNOWN, 'Expected graduation date is not recorded in the profile')
    label = grad.strftime('%B %Y')
    earliest = earliest_start_date()
    floor = earliest if earliest and earliest > grad else grad
    floor_label = (f'earliest {floor.strftime("%B %Y")} start' if floor != grad
                   else f'{label} graduation')
    if facts:
        verdict = _timing_from_facts(facts, grad, floor)
        if verdict is not None:
            return verdict

    for cue in _START_CUE.finditer(text):
        filler = _START_FILLER.match(text, cue.end())
        found = _DATE_RE.match(text, filler.end() if filler else cue.end())
        if not found:
            continue
        parsed = _parse_date(found)
        evidence = find_evidence(text, re.escape(cue.group(0).strip()[:40])) or found.group(0)
        early = _before(parsed, floor)
        if early is True:
            return _check(FAIL, f'Stated start ({found.group(0).strip()}) is before your '
                                f'{floor_label}', evidence)
        if early is False:
            return _check(OK, f'Stated start ({found.group(0).strip()}) is on or after your '
                              f'{floor_label}', evidence)
        return _check(UNKNOWN, f'Start stated only as {found.group(0).strip()}; the month '
                               f'is needed to compare with your {floor_label}', evidence)

    windows = []
    for cue in _GRAD_CUE.finditer(text):
        window = text[cue.start():cue.end() + 140]
        dates = [_parse_date(m) for m in _DATE_RE.finditer(window)]
        if dates:
            windows.append((dates, find_evidence(text, re.escape(cue.group(0))) or window))
    for dates, evidence in windows:
        for year, month, _ in dates:
            # A graduation window naming the candidate's graduation year in a
            # term that has ended by the end of summer covers a May graduate.
            if year == grad.year and (month is None or month <= 8):
                return _check(OK, f'Graduation window includes {label}', evidence)
    if windows:
        years = sorted({y for dates, _ in windows for y, _, _ in dates})
        return _check(UNKNOWN, 'Graduation window stated (' + ', '.join(map(str, years))
                      + f') but it does not clearly include {label}', windows[0][1])
    if _IMMEDIATE.search(text):
        return _check(UNKNOWN, f'Asks for an immediate start, before your {label} graduation; '
                               'confirm a deferred start is possible',
                      find_evidence(text, _IMMEDIATE.pattern))
    if _NEW_GRAD_LABEL.search(text):
        return _check(UNKNOWN, 'Labelled new grad, but no graduation window or start date is '
                               f'stated, so {label} compatibility is unconfirmed')
    return _check(UNKNOWN, 'No graduation window or start date stated')


def _sources(source, source_list):
    """Every source that has listed the posting, lower-cased.

    A merge moves ``source`` to the most authoritative origin (a Workday
    rediscovery replaces github_newgrad), but the earlier listing is still
    evidence: SimplifyJobs' new-grad feed is full-time by construction.
    """
    import json
    names = {(source or '').lower()}
    if isinstance(source_list, str):
        try:
            source_list = json.loads(source_list)
        except ValueError:
            source_list = []
    names.update(str(s).lower() for s in (source_list or []))
    return names - {''}


def assess_full_time(title, text, source=None, source_list=None):
    if _NOT_FULL_TIME_TITLE.search(title or ''):
        return _check(FAIL, 'Title names a non-full-time role',
                      find_evidence(title, _NOT_FULL_TIME_TITLE.pattern))
    for field in _TYPE_FIELD.finditer(text):
        value = field.group('value').lower()
        if value.startswith('full') or value == 'regular':
            continue
        return _check(FAIL, f'Posting lists the role as {field.group("value")}', field.group(0))
    fte = _FTE_FIELD.search(text)
    if fte:
        raw = fte.group('pct') or fte.group('pct2')
        pct = float(raw) * (100 if float(raw) <= 1 and '.' in raw else 1)
        if 0 < pct < 100:
            return _check(FAIL, f'Posting lists the appointment at {pct:g}% FTE (part-time)',
                          fte.group(0).strip(), matched_text=fte.group(0).strip())
    fixed = _FIXED_TERM.search(text)
    if fixed:
        return _check(REVIEW, 'Fixed-term / limited appointment: confirm it is the '
                              'permanent full-time role you want',
                      find_evidence(text, re.escape(fixed.group(0))),
                      matched_text=fixed.group(0).strip())
    for field in _TYPE_FIELD.finditer(text):
        if field.group('value').lower().startswith('full'):
            return _check(OK, 'Posting states full-time', field.group(0))
    phrase = _FULL_TIME_PHRASE.search(text)
    if phrase and not _FULL_AND_PART.search(text[max(0, phrase.start() - 20):phrase.end() + 20]):
        return _check(OK, 'Posting states full-time', find_evidence(text, re.escape(phrase.group(0))))
    if _sources(source, source_list) & set(FULL_TIME_FEEDS):
        return _check(OK, "Listed on SimplifyJobs' full-time new-grad feed")
    return _check(UNKNOWN, 'Full-time status is not stated in the posting')


def assess_degree(title, text, education):
    if _BACHELOR_STUDENT.search(text):
        return _check(REVIEW, "Asks for a current Bachelor's student; you will hold an M.S.",
                      find_evidence(text, _BACHELOR_STUDENT.pattern))
    if _BACHELOR_TRACK_TITLE.search(title or ''):
        return _check(REVIEW, "Opening is the Bachelor's-level track; you will graduate with an "
                              "M.S. — check whether a Master's track exists")
    education = education or {}
    if education.get('required') and education.get('score', 0) < 50:
        return _check(REVIEW, '; '.join(education.get('risks') or ['Degree requirement not met']),
                      education.get('evidence'))
    if education.get('required'):
        return _check(OK, '; '.join(education.get('reasons') or ['Degree requirement met']),
                      education.get('evidence'))
    return _check(OK, 'No specific degree requirement stated')


#: services/experience.requirement_evidence status -> check status. A hard
#: 2+ year minimum is held at review here and screened out of the shortlist
#: (services/shortlist); the band and Apply wait for a person (#39), the
#: scores never move.
_REQUIREMENT_STATUS = {'eligible': OK, 'exception': REVIEW, 'review': UNKNOWN,
                       'excluded': REVIEW, 'unverified': UNKNOWN}


def assess_experience(experience, requirement=None):
    """Required vs preferred, without assuming the candidate has zero years.

    ``requirement`` is ``services.experience.requirement_evidence``: when
    given it decides, quoting the posting, and is attached under
    ``details`` for the card.
    """
    exp = experience or {}
    if exp.get('hard_drop'):
        return _check(FAIL, '; '.join(exp.get('reasons') or ['Experience hard drop']),
                      (exp.get('evidence') or [None])[0])
    if requirement and requirement.get('status'):
        quote = ((requirement.get('alternative') or requirement.get('exception')
                  or (requirement.get('required') or {}).get('quote'))
                 if requirement['status'] != 'eligible' or requirement.get('alternative')
                 else (requirement.get('required') or {}).get('quote')
                 or ((requirement.get('qualifies') or [{}])[0]).get('quote'))
        return _check(_REQUIREMENT_STATUS[requirement['status']],
                      f"{requirement['label']}: {requirement['reason']}", quote,
                      requirement_status=requirement['status'])
    required = exp.get('required_years')
    if required:
        top = exp.get('max_required_years')
        span = (f'{required:g}+ to {top:g}+' if top and top > required
                else f'{required:g}+')
        return _check(UNKNOWN,
                      f'Requires {span} years of experience (required, not preferred); '
                      'your experience is internships, research and a founder role, '
                      "and whether those count is the employer's call — confirm",
                      (exp.get('evidence') or [None])[0])
    preferred = exp.get('preferred_years')
    if preferred:
        return _check(OK, f'{preferred:g}+ years preferred, not required — not a barrier',
                      (exp.get('evidence') or [None])[0])
    return _check(OK, 'No years-of-experience requirement stated')


def _refusal_naming(text, token):
    """``(sentence, matched)`` for a sponsorship-refusal sentence that names
    ``token`` — "no sponsorship is available for H-1B, F-1, OPT, CPT"."""
    for sentence in sentences(text):
        if not re.search(token, sentence, re.I):
            continue
        for pattern, _ in Config.AUTH_BLOCKING_PATTERNS:
            found = re.search(pattern, sentence, re.I)
            if found:
                return sentence, found.group(0).strip()
    return None


def _quoted(reason, matched):
    return f'{reason} ("{matched}")' if matched else reason


def assess_authorization(auth):
    """Visa sponsorship, now or in the future."""
    auth = auth or {}
    status = auth.get('status') or 'unknown'
    reason, evidence = auth.get('reason'), auth.get('evidence')
    matched = auth.get('matched_text')
    if status == 'red':
        return _check(FAIL, _quoted(f'Hard sponsorship/authorization failure: {reason}', matched),
                      evidence, matched_text=matched)
    if status == 'yellow':
        # Includes a bare sponsorship refusal: it does not say how OPT is
        # treated, so it is a question for the employer (sponsorship.py).
        questions = [Q_OPT, Q_SPONSOR] if 'OPT' in (reason or '') else [Q_SPONSOR]
        return _check(REVIEW, _quoted(f'Needs investigation: {reason}', matched),
                      evidence, matched_text=matched, questions=questions)
    if status == 'green':
        if matched and _OPT_ACCEPT.search(matched) and 'sponsor' not in matched.lower():
            # "Open to OPT" admits an OPT start; it says nothing about the
            # sponsorship needed once OPT ends. The opt check credits it.
            return _check(UNKNOWN, 'Accepts OPT/F-1 candidates, but sponsorship after OPT '
                                   'is not stated', evidence, matched_text=matched,
                          questions=[Q_SPONSOR])
        return _check(OK, _quoted(reason, matched), evidence, matched_text=matched)
    return _check(UNKNOWN, 'Sponsorship is not stated in the posting', questions=[Q_SPONSOR])


def _work_authorization():
    return getattr(Config, 'WORK_AUTHORIZATION', None) or {}


def assess_opt(text):
    """Does the posting accept a candidate on (post-completion) OPT?"""
    if not _work_authorization().get('opt_eligible'):
        return _check(OK, 'OPT does not apply to your profile')
    refusal = _OPT_REFUSAL.search(text)
    if refusal:
        return _check(FAIL, _quoted('Employer will not accept OPT/CPT/F-1 candidates',
                                    refusal.group(0).strip()),
                      find_evidence(text, re.escape(refusal.group(0))),
                      matched_text=refusal.group(0).strip())
    named = _refusal_naming(text, r'\b' + _REGULAR_OPT_TOKEN + r'\b')
    if named:
        return _check(FAIL, _quoted('OPT/CPT/F-1 named in a sponsorship refusal', named[1]),
                      named[0], matched_text=named[1])
    accept = next((m for m in _OPT_ACCEPT.finditer(text)
                   if not _NEGATED_BEFORE.search(text[max(0, m.start() - 25):m.start()])), None)
    if accept:
        return _check(OK, _quoted('Posting accepts OPT/F-1 candidates', accept.group(0).strip()),
                      find_evidence(text, re.escape(accept.group(0))),
                      matched_text=accept.group(0).strip())
    mention = _OPT_MENTION.search(text)
    if mention:
        return _check(REVIEW, f'Needs investigation: posting mentions {mention.group(0)} '
                              'without saying whether it is accepted',
                      find_evidence(text, r'\b' + re.escape(mention.group(0)) + r'\b'),
                      matched_text=mention.group(0), questions=[Q_OPT])
    return _check(UNKNOWN, 'Whether OPT candidates are accepted is not stated',
                  questions=[Q_OPT])


def _everify_from_lookup(lookup):
    """How the external USCIS E-Verify lookup may be described.

    ``lookup`` is ``{'listed': bool|None, 'match': 'exact'|'fuzzy'|None}``.
    Only an exact normalized-name match is reliable enough to call
    participation confirmed; anything else — including a stored match whose
    kind was not recorded (``Job.is_everify`` alone) — is a possible match.
    """
    lookup = lookup or {}
    if not lookup.get('listed'):
        return None
    if lookup.get('match') == 'exact':
        return {'state': 'confirmed', 'source': 'external_lookup',
                'label': 'Listed in the USCIS E-Verify employer search (exact name match; '
                         'external lookup, not the posting)'}
    return {'state': 'possible', 'source': 'external_lookup',
            'label': 'Possible name match on the USCIS E-Verify list — verify'}


def assess_stem_opt(text, auth=None, everify_lookup=None):
    """STEM OPT extension: an E-Verify employer that will complete Form I-983.

    E-Verify is tracked here, separately, because it is a STEM OPT
    requirement — never evidence of visa sponsorship. Each item records
    where its evidence came from: the employer's posting, or an external
    E-Verify lookup (see ``_everify_from_lookup``).

    * an explicit refusal (STEM OPT, E-Verify participation or the I-983)
      fails, quoting the exact words;
    * an explicit statement of STEM OPT support is ok, and the details say
      what it confirms;
    * E-Verify and I-983 both confirmed is ok — I-983 support is never
      inferred from E-Verify;
    * anything else is unknown, with the questions to ask the employer.
    Silence is never a refusal.
    """
    if not _work_authorization().get('stem_opt_eligible'):
        return _check(OK, 'STEM OPT does not apply to your profile')

    for pattern, what in ((_STEM_REFUSAL, 'Employer will not support STEM OPT'),
                          (_EVERIFY_NO, 'Employer does not participate in E-Verify, which '
                                        'STEM OPT requires')):
        refusal = pattern.search(text)
        if refusal:
            matched = refusal.group(0).strip()
            return _check(FAIL, _quoted(what, matched), find_evidence(text, re.escape(matched)),
                          matched_text=matched, source='posting')
    named = _refusal_naming(text, r'\bstem[\s\-]?opt\b|\bi[\s\-]?983\b')
    if named:
        return _check(FAIL, _quoted('STEM OPT named in a sponsorship refusal', named[1]),
                      named[0], matched_text=named[1], source='posting')

    support = _STEM_SUPPORT.search(text)
    everify_yes = _EVERIFY_YES.search(text)
    everify_mention = (auth or {}).get('everify_evidence')
    i983_yes = _I983_YES.search(text)
    i983_mention = _I983.search(text)
    lookup = _everify_from_lookup(everify_lookup)

    if everify_yes:
        everify = {'state': 'confirmed', 'source': 'posting',
                   'label': 'Employer states it participates in E-Verify',
                   'evidence': everify_yes.group(0).strip()}
    elif lookup and lookup['state'] == 'confirmed':
        everify = dict(lookup, evidence=None)
    elif everify_mention:
        everify = {'state': 'unknown', 'source': 'posting',
                   'label': 'Posting mentions E-Verify but does not say the employer participates',
                   'evidence': everify_mention}
    elif lookup:
        everify = dict(lookup, evidence=None)
    else:
        everify = {'state': 'unknown', 'source': None,
                   'label': 'Not stated in the posting; no E-Verify lookup match', 'evidence': None}

    if i983_yes:
        form = {'state': 'confirmed', 'source': 'posting',
                'label': 'Employer states it will complete Form I-983',
                'evidence': i983_yes.group(0).strip()}
    elif i983_mention:
        form = {'state': 'unknown', 'source': 'posting',
                'label': 'Posting names Form I-983 without saying it will be completed',
                'evidence': find_evidence(text, re.escape(i983_mention.group(0)))}
    else:
        form = {'state': 'unknown', 'source': None, 'label': 'Not stated in the posting',
                'evidence': None}

    details = {'stem_opt_statement': support.group(0).strip() if support else None,
               'e_verify': everify, 'form_i983': form}

    if support:
        statement = support.group(0).strip()
        confirms = ['STEM OPT support']
        confirms += ['E-Verify participation'] if everify['source'] == 'posting' and everify['state'] == 'confirmed' else []
        confirms += ['Form I-983'] if form['state'] == 'confirmed' else []
        details['confirms'] = confirms
        return _check(OK, _quoted('Employer states it supports STEM OPT', statement)
                      + ' — confirms: ' + ', '.join(confirms),
                      find_evidence(text, re.escape(statement)), matched_text=statement,
                      source='posting', details=details)

    if everify['state'] == 'confirmed' and form['state'] == 'confirmed':
        details['confirms'] = ['E-Verify participation', 'Form I-983']
        return _check(OK, f"STEM OPT requirements confirmed — E-Verify: {everify['label']}; "
                          f"Form I-983: {form['label']}",
                      everify['evidence'] or form['evidence'], details=details)

    questions = []
    if everify['state'] != 'confirmed':
        questions.append(Q_EVERIFY)
    if form['state'] != 'confirmed':
        questions.append(Q_I983)
    nothing = (everify['source'] is None and form['source'] is None)
    if nothing:
        reason = ('STEM OPT not discussed in the posting — unknown, needs investigation '
                  '(not a refusal)')
    else:
        reason = (f"STEM OPT not fully confirmed — E-Verify: {everify['label']}; "
                  f"Form I-983: {form['label']}")
    return _check(UNKNOWN, reason, everify['evidence'] or form['evidence'],
                  details=details, questions=questions)


def assess_location(location):
    eligible = (location or {}).get('us_eligible')
    if eligible is True:
        return _check(OK, 'US worksite')
    if eligible is False:
        # A clamp, not a hard failure — same rule as AGENTS.md #27.
        return _check(REVIEW, 'Stated worksite is outside the US')
    return _check(UNKNOWN, 'US worksite not established from the posting')


def assess_link(job):
    from services.lifecycle import CLOSED, STALE, evaluate as lifecycle_of
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    url = get('application_url') or ''
    lowered = url.lower()
    if not url:
        return _check(UNKNOWN, 'No application link stored')
    employer_url = get('employer_apply_url')
    destination = get('apply_link_status')
    for marker in getattr(Config, 'RELAY_APPLY_URL_MARKERS', ()):
        if marker in lowered:
            if employer_url and destination == 'verified':
                # Found from the relay listing by requisition, and checked
                # on the employer's own board (services/apply_link).
                break
            return _check(REVIEW, "Link is a job-board page, not the employer's application", url)
    status = lifecycle_of(job)
    if status['status'] == CLOSED:
        return _check(FAIL, 'Posting closed: ' + status['reason'], url)
    if status['status'] == STALE:
        return _check(REVIEW, status['reason'], url)
    if destination in ('mismatch', 'generic_redirect', 'job_board'):
        return _check(REVIEW, 'Apply link does not lead to this requisition on the employer '
                              f'site ({destination.replace("_", " ")})', employer_url or url)
    if destination == 'verified' and employer_url:
        return _check(OK, "Employer application verified on the employer's own board",
                      employer_url)
    if (get('application_url_status') or 'unknown') != 'verified':
        return _check(UNKNOWN, f"Employer link not verified ({get('application_url_status') or 'unknown'})", url)
    return _check(OK, 'Employer application page verified live', url)


def _requirement(title, description):
    from services.experience import requirement_evidence
    return requirement_evidence(title, description)


def evaluate(job, match, preview_only=False, facts=None):
    """Run every check. Returns ``{status, failures, open_items, checks}``."""
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    title = get('title') or ''
    text = clean_html(f"{title}. {get('description') or ''}")
    if facts is None:
        from services import posting_facts
        facts = posting_facts.extract(title, get('description'), get('location'),
                                      (match.get('location') or {}).get('remote_type'))

    checks = {
        'authorization': assess_authorization(match.get('authorization')),
        'opt': assess_opt(text),
        # The stored list match does not record whether it was exact, so
        # it is only ever a possible match (see _everify_from_lookup).
        'stem_opt': assess_stem_opt(text, match.get('authorization'),
                                    {'listed': get('is_everify'),
                                     'match': get('everify_match')}),
        'experience': assess_experience(
            match.get('experience'),
            None if (not match.get('has_description', True) or preview_only)
            else _requirement(title, get('description'))),
        'timing': assess_timing(text, facts=facts),
        'full_time': assess_full_time(title, text, get('source'), get('source_list')),
        'degree': assess_degree(title, text, match.get('education')),
        'location': assess_location(match.get('location')),
        'link': assess_link(job),
    }
    if not match.get('has_description', True) or preview_only:
        checks['description'] = _check(
            UNKNOWN, "Only a preview or no posting text has been read; requirements "
                     "were not checked against the employer's posting")
    if (match.get('role') or {}).get('avoid'):
        checks['role'] = _check(FAIL, '; '.join(match['role'].get('reasons') or ['Off-target role']))

    failures = [dict(check=k, **v) for k, v in checks.items() if v['status'] == FAIL]
    open_items = [dict(check=k, **v) for k, v in checks.items() if v['status'] in (UNKNOWN, REVIEW)]
    status = FAILED if failures else NEEDS_REVIEW if open_items else READY
    return {'status': status, 'failures': failures, 'open_items': open_items, 'checks': checks}


#: Work-authorization states shown on the card and offered as a filter.
#: ``unknown`` is silence and is never read as either answer.
AUTH_BLOCKED, AUTH_VERIFY, AUTH_SUPPORTED, AUTH_NOT_STATED = (
    'blocked', 'verify', 'supported', 'unknown')
WORK_AUTH_STATES = (AUTH_BLOCKED, AUTH_VERIFY, AUTH_SUPPORTED, AUTH_NOT_STATED)
WORK_AUTH_LABELS = {
    AUTH_BLOCKED: 'Ruled out',
    AUTH_VERIFY: 'Unclear — verify',
    AUTH_SUPPORTED: 'Sponsorship / OPT stated',
    AUTH_NOT_STATED: 'Not stated',
}
#: The three checks that decide it, in the order a reason is quoted from.
WORK_AUTH_CHECKS = ('authorization', 'opt', 'stem_opt')

START_FITS, START_UNKNOWN, START_CONFLICT = 'fits', 'unknown', 'conflict'
START_FIT_STATES = (START_FITS, START_UNKNOWN, START_CONFLICT)
START_FIT_LABELS = {
    START_FITS: 'Start date fits',
    START_UNKNOWN: 'Start date not stated',
    START_CONFLICT: 'Start date conflicts',
}


def work_authorization_state(verdict):
    """``{state, label, reason, evidence}`` from a stored verdict's checks.

    Precedence: any explicit refusal or hard block (citizenship, clearance,
    a future-scoped refusal, OPT / STEM OPT refused) is ``blocked``; then
    anything ambiguous is ``verify``; then an explicit statement that
    sponsorship or OPT is accepted is ``supported``; silence is ``unknown``.
    ``app.get_jobs`` filters with the same rules in SQL.
    """
    checks = (verdict or {}).get('checks') or {}
    if not checks:
        return {'state': None, 'label': None, 'reason': None, 'evidence': None}

    def state(status):
        hit = next((checks[n] for n in WORK_AUTH_CHECKS
                    if (checks.get(n) or {}).get('status') == status), None)
        return hit
    for status, key in ((FAIL, AUTH_BLOCKED), (REVIEW, AUTH_VERIFY)):
        hit = state(status)
        if hit:
            return {'state': key, 'label': WORK_AUTH_LABELS[key],
                    'reason': hit.get('reason'), 'evidence': hit.get('evidence')}
    for name in ('authorization', 'opt'):
        hit = checks.get(name) or {}
        if hit.get('status') == OK:
            return {'state': AUTH_SUPPORTED, 'label': WORK_AUTH_LABELS[AUTH_SUPPORTED],
                    'reason': hit.get('reason'), 'evidence': hit.get('evidence')}
    hit = checks.get('authorization') or {}
    return {'state': AUTH_NOT_STATED, 'label': WORK_AUTH_LABELS[AUTH_NOT_STATED],
            'reason': hit.get('reason') or 'Work authorization not mentioned in the posting',
            'evidence': None}


def start_fit_state(verdict):
    """``{state, label, reason}`` from the timing check (start date or
    graduation window against a June 2027 start)."""
    timing = ((verdict or {}).get('checks') or {}).get('timing')
    if not timing:
        return {'state': None, 'label': None, 'reason': None}
    key = {OK: START_FITS, FAIL: START_CONFLICT}.get(timing.get('status'), START_UNKNOWN)
    return {'state': key, 'label': START_FIT_LABELS[key], 'reason': timing.get('reason')}


def _check(status, reason, evidence=None, **extra):
    return {'status': status, 'reason': reason, 'evidence': evidence, **extra}
