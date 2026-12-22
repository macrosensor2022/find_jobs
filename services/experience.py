"""Structured experience-requirement analysis.

The goal is to reject jobs the candidate genuinely cannot get (a Staff role
asking for 8+ years) without rejecting a good role because one sentence
happens to mention "5 years of industry trends".
"""

import re

from config.settings import Config
from services.role_classifier import detect_seniority
from services.text_utils import clean_html, find_evidence, sentences

_NUM_WORDS = {
    'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5,
    'six': 6, 'seven': 7, 'eight': 8, 'nine': 9, 'ten': 10,
}

# "3+ years", "3-5 years", "minimum of 4 years", "four years of experience",
# "Two to three years" (U.S. Bank). A spelled-out range used to match only its
# last word, so "Two to three years" read as 3 and hard-dropped a 2-year role.
_NUM_WORD = r'one|two|three|four|five|six|seven|eight|nine|ten'
_YEARS_RE = re.compile(
    r'(?:(\d{1,2})\s*(?:\+|plus)?\s*(?:-|–|to)\s*(\d{1,2})|'
    r'\b(' + _NUM_WORD + r')\s*(?:-|–|to)\s*(' + _NUM_WORD + r')|'
    r'(\d{1,2})\s*(?:\+|plus)?|'
    r'\b(' + _NUM_WORD + r'))\s*'
    r'(?:\+\s*)?(?:years?|yrs?)\b',
    re.I,
)
_PREFERRED_CUE = re.compile(
    r'\b(prefer|preferred|preferably|nice to have|plus|bonus|desirable|ideally|'
    r'a plus|advantageous)\b', re.I,
)
_REQUIRED_CUE = re.compile(
    r'\b(require[sd]?|must have|minimum|at least|need|mandatory|essential)\b', re.I,
)
# Sentences where a year count is not an experience requirement.
_NOT_A_REQUIREMENT = re.compile(
    r'\b(founded|since \d{4}|over \d+ years (?:of )?(?:innovation|history|serving|'
    r'excellence|growth)|\d+ years? ago|past \d+ years|last \d+ years|'
    r'in business|anniversary)\b', re.I,
)
_EARLY_CAREER_RE = re.compile(
    r'\b(new grad(?:uate)?s?|university grad(?:uate)?|recent grad(?:uate)?s?|'
    r'entry[\s\-]?level|early career|no (?:prior )?experience (?:is )?(?:required|necessary)|'
    r'0[\s\-]*(?:to|-)?\s*2 years|graduating (?:in )?20\d\d|campus hire|'
    r'rotational program|graduate program|emerging talent)\b', re.I,
)
_AGE_AFTER = re.compile(r'\s*(?:of\s+age|old)\b', re.I)
_TENURE_BEFORE = re.compile(
    r'\b(?:with|for|boasting|celebrating)\s+(?:over|more\s+than|nearly|almost|some)\s*$', re.I)
# A ceiling, not a floor: "Less than one year of relevant experience"
# (Tyson Foods Data Engineer I, 2026-10-28) was read as 1+ years required.
_CEILING_BEFORE = re.compile(
    r'\b(?:less\s+than|fewer\s+than|under|up\s+to|no\s+more\s+than|at\s+most)\s*$', re.I)
# A substitute for the degree, not an extra requirement: "Bachelor's degree
# ..., or In lieu of education, 4 years of relevant experience" (HNTB Data
# Analyst I) was read as 4+ years required, hard-failing a new-grad role.
_IN_LIEU_BEFORE = re.compile(
    r'\b(?:in\s+lieu\s+of|instead\s+of|in\s+place\s+of)\b[^.;]{0,60}$', re.I)
_INTERN_RE = re.compile(r'\b(intern(?:ship)?|co[\s\-]?op|coop)\b', re.I)
#: Workday's structured fields put the number after the label: "Minimum
#: Years of Work Experience: 2 Preferred Years of Work Experience: 3" (The
#: Home Depot). The sentence parser needs "N years", so these were missed and
#: a hard two-year minimum read as "no requirement stated".
_FIELD_YEARS_RE = re.compile(
    r'\b(?P<cue>minimum|required|preferred)\s+years\s+of\s+(?:[a-z]+\s+){0,2}?experience'
    r'\s*(?:\(\s*years?\s*\))?\s*[:\-]\s*(?P<years>\d{1,2})(?!\s*(?:%|\d))', re.I)


#: A section heading that starts the next block of a run-on posting: the
#: trailing-cue check stops there. "minimum of 0 years relevant experience
#: Preferred Qualifications Proficiency with Python" (Medtronic) read the next
#: section's heading as "0 years preferred".
_NEXT_HEADING = re.compile(
    r'\b(?:preferred|desired|minimum|required|basic|additional|bonus)\s+'
    r'(?:qualifications?|requirements?|skills|education|experience\s*:)', re.I)
#: Sentence boundaries for requirement text. Unlike text_utils.sentences it
#: never truncates (a Workday description often arrives as one 3,000-character
#: "sentence", and a year count past character 400 was silently dropped) and a
#: hyphen is a bullet only when it does not sit between two numbers, so
#: "Experience Range I: 0 - 2 years" stays one range (KISS).
_REQUIREMENT_SPLIT = re.compile(
    r'(?<=[.!?;])\s+|\n+|(?:^|\s)[•\*]\s+|(?<!\d)\s[\-–]\s+(?!\d)')


def _requirement_sentences(text):
    out = []
    for part in _REQUIREMENT_SPLIT.split(clean_html(text or '')):
        part = (part or '').strip(' \t*•')
        if len(part) >= 12:
            out.append(part)
    return out


def _is_preferred(sentence, start, end):
    """Is the year count at ``sentence[start:end]`` a preferred qualification?

    Decided by the cue nearest the number, not by the whole sentence. Posting
    text often loses its line breaks, so "Minimum Qualifications: Bachelor's
    ... Preferred Qualifications: 1-2 years of related experience" arrives as
    one sentence; reading the sentence as a whole saw "Minimum" and called the
    preferred 1-2 years a requirement (Applied Materials, 2026-10-09).

    A trailing cue in the same clause wins ("2+ years preferred"); otherwise
    the closest heading or cue before the number decides. No cue at all
    means required — an unqualified "3 years of experience" is a requirement.
    """
    after = re.split(r'[;,.]', sentence[end:end + 80], maxsplit=1)[0]
    heading = _NEXT_HEADING.search(after)
    if heading:
        after = after[:heading.start()]
    if _PREFERRED_CUE.search(after) and not _REQUIRED_CUE.search(after):
        return True
    if _REQUIRED_CUE.search(after):
        return False
    before = sentence[:start]
    preferred_at = [m.end() for m in _PREFERRED_CUE.finditer(before)]
    if not preferred_at:
        return False
    required_at = [m.end() for m in _REQUIRED_CUE.finditer(before)]
    return not required_at or max(preferred_at) > max(required_at)


def _extract_year_mentions(text):
    """Yield (years, is_preferred, evidence) for genuine experience mentions.
    The evidence is the words around the figure, not the whole sentence:
    requirement sentences are no longer truncated, and a 3,000-character
    "sentence" quoted as evidence would hide the figure it is evidence for."""
    return [(m['years'], m['preferred'], _mention_quote(m)) for m in _year_mentions(text)]


def _field_mentions(text):
    """Structured "Minimum Years of Work Experience: 2" fields."""
    out = []
    for match in _FIELD_YEARS_RE.finditer(text):
        years = float(match.group('years'))
        out.append({'years': years, 'high': None,
                    'preferred': match.group('cue').lower() == 'preferred',
                    'sentence': match.group(0).strip(), 'start': 0, 'end': 0, 'field': True})
    return out


def _year_mentions(text):
    """Every genuine experience mention as a dict: ``years`` (the floor),
    ``high`` (the top of a range, else None), ``preferred``, ``sentence`` and
    the match span inside that sentence."""
    out = _field_mentions(text)
    for sentence in _requirement_sentences(text):
        # Company history ("founded", "in business for 30 years") rules out
        # only the year counts near it: sentences are no longer truncated, so
        # one mention of "founded" in a 3,000-character block must not hide
        # the requirements in the rest of it.
        history = [h.span() for h in _NOT_A_REQUIREMENT.finditer(sentence)]
        if history and len(sentence) <= 400:
            continue
        if not re.search(r'\b(experience|exp\b|background|working)\b', sentence, re.I):
            # A bare year count with no experience context is unreliable.
            if not re.search(r'\d{1,2}\s*\+?\s*(?:years?|yrs?)\b', sentence, re.I):
                continue
            if not re.search(r'\b(years?|yrs?)\s+(?:in|with|of)\b', sentence, re.I):
                continue
        for match in _YEARS_RE.finditer(sentence):
            # "At least 18 years of age" (T-Mobile) is an age requirement;
            # "With over 60 years of experience, AMA specializes..." is the
            # employer's history. Both were read as required experience.
            if _AGE_AFTER.match(sentence, match.end()):
                continue
            if any(a - 80 <= match.start() <= b + 80 for a, b in history):
                continue
            if _TENURE_BEFORE.search(sentence[max(0, match.start() - 30):match.start()]):
                continue
            low, high, word_low, word_high, single, word = match.groups()
            if word_low:
                low = str(_NUM_WORDS[word_low.lower()])
                high = str(_NUM_WORDS[word_high.lower()])
            if _IN_LIEU_BEFORE.search(sentence[max(0, match.start() - 70):match.start()]):
                continue
            span = {'sentence': sentence, 'start': match.start(), 'end': match.end(),
                    'field': False,
                    'preferred': _is_preferred(sentence, match.start(), match.end())}
            if _CEILING_BEFORE.search(sentence[max(0, match.start() - 25):match.start()]):
                # States how little is needed, so nothing is required.
                out.append(dict(span, years=0.0, high=None))
                continue
            if low:
                years = float(low)
            elif single:
                years = float(single)
            elif word:
                years = float(_NUM_WORDS[word.lower()])
            else:
                continue
            out.append(dict(span, years=years, high=float(high) if high else None))
    return out


def analyze_experience(title, description):
    """Return a structured, explainable experience assessment."""
    title = title or ''
    desc = clean_html(description or '')
    combined = f'{title}. {desc}'

    seniority = detect_seniority(title)
    mentions = _extract_year_mentions(combined)

    required = [m for m in mentions if not m[1]]
    preferred = [m for m in mentions if m[1]]

    required_years = min((m[0] for m in required), default=None)
    preferred_years = min((m[0] for m in preferred), default=None)
    max_required = max((m[0] for m in required), default=None)

    evidence = []
    hard_drop = False
    reasons = []
    risks = []

    if required:
        pick = min(required, key=lambda m: m[0])
        evidence.append(pick[2])
    elif preferred:
        pick = min(preferred, key=lambda m: m[0])
        evidence.append(pick[2])

    is_intern = bool(_INTERN_RE.search(title))
    is_early = bool(_EARLY_CAREER_RE.search(combined))

    if getattr(Config, 'SEEKING_FULL_TIME_NEW_GRAD', True) and is_intern:
        hard_drop = True
        reasons.append('Internship/co-op role, but you are targeting full-time')

    if seniority == 'senior':
        hard_drop = True
        reasons.append('Senior/staff/principal/lead title')
        senior_evidence = find_evidence(
            title, r'senior|sr\.?|staff|principal|lead|architect|manager|director'
        )
        if senior_evidence:
            evidence.append(senior_evidence)

    drop_threshold = float(Config.EXP_HARD_DROP_YEARS)
    if required_years is not None and required_years >= 5:
        hard_drop = True
        reasons.append(f'Requires {required_years:g}+ years of experience')
    elif required_years is not None and required_years >= drop_threshold:
        if is_early:
            # Contradictory posting: keep it but flag the risk.
            risks.append(
                f'Description mentions {required_years:g}+ years despite '
                f'early-career language'
            )
        else:
            hard_drop = True
            reasons.append(f'Requires {required_years:g}+ years of experience')

    score = _score(required_years, preferred_years, seniority, is_early, hard_drop)

    if is_early and not hard_drop:
        reasons.append('Explicitly open to new grads / early career')
    if required_years is None and preferred_years is None and not hard_drop:
        reasons.append('No explicit years-of-experience requirement found')
    if preferred_years is not None and preferred_years >= drop_threshold:
        risks.append(f'{preferred_years:g}+ years preferred (not required)')
    if max_required is not None and required_years is not None and max_required > required_years:
        risks.append(f'Range up to {max_required:g} years mentioned')

    return {
        'required_years': required_years,
        # The largest required figure, so a reason can say "1+ to 3+ years"
        # instead of understating a posting that also asks for 3+.
        'max_required_years': max_required,
        'preferred_years': preferred_years,
        'seniority': seniority,
        'is_early_career': is_early,
        'is_internship': is_intern,
        'hard_drop': hard_drop,
        'score': score,
        'evidence': evidence[:2],
        'reasons': reasons,
        'risks': risks,
    }


def _score(required_years, preferred_years, seniority, is_early, hard_drop):
    if hard_drop:
        return 0.0
    if required_years is None:
        base = 90.0 if is_early else 72.0
    elif required_years <= 1:
        base = 100.0
    elif required_years <= 2:
        base = 88.0
    elif required_years < 3:
        base = 76.0
    elif required_years < 4:
        base = 55.0
    else:
        base = 30.0

    if preferred_years is not None and preferred_years >= 3:
        base -= 8.0
    if seniority == 'mid':
        base -= 10.0
    if seniority == 'entry':
        base = min(100.0, base + 6.0)
    return round(max(0.0, min(100.0, base)), 1)


# ---------------------------------------------------------------------------
# Experience requirement against what the candidate actually has
# ---------------------------------------------------------------------------
# analyze_experience() above scores the posting; requirement_evidence() below
# answers the user's question for one requisition -- "can I apply on
# experience?" -- with the posting's own words for every part of the answer
# (user brief, 2026-11-30). One extractor, read by the eligibility gate and
# the shortlist alike, so the two cannot disagree.

ELIGIBLE, EXCEPTION, REVIEW, EXCLUDED, UNVERIFIED = (
    'eligible', 'exception', 'review', 'excluded', 'unverified')
REQUIREMENT_LABELS = {
    ELIGIBLE: 'Eligible on experience',
    EXCEPTION: 'Eligible for review — the posting states an exception',
    REVIEW: 'Review experience',
    EXCLUDED: 'Experience minimum not met',
    UNVERIFIED: 'Experience unverified',
}

#: Degree a year count is attached to: "Bachelor's degree and 2 years ... OR
#: Master's degree with a minimum of 0 years" (Medtronic) is two paths.
_PATH_RE = re.compile(
    r"\b(?P<master>master'?s?|m\.\s?s\.?|msc?|graduate\s+degree)\b"
    r"|\b(?P<bachelor>bachelor'?s?|b\.\s?s\.?|b\.?a\.|undergraduate\s+degree)\b"
    r"|\b(?P<phd>ph\.?\s?d\.?|doctora(?:l|te))\b", re.I)
#: "OR" that starts another degree's path inside one requirement sentence.
_PATH_SPLIT = re.compile(r"\bor\b(?=\s+(?:an?\s+)?(?:master|bachelor|ph\.?\s?d|m\.\s?s|b\.\s?s))", re.I)
#: An explicit exception to a stated minimum. "strong recent graduates with
#: relevant internships considered" (KISS) is the shape the user named.
_EXCEPTION_RE = re.compile(
    r'\b(?:recent|new|university|college)\s+(?:college\s+)?grad(?:uate)?s?\b[^.;)]{0,80}?'
    r'\b(?:considered|welcome[ds]?|encouraged|eligible|may\s+(?:also\s+)?apply|will\s+be\s+considered)\b'
    r'|\b(?:internships?|co-?ops?|academic|research|coursework|projects?)\b[^.;)]{0,40}?'
    r'\b(?:count(?:s|ed)?\s+(?:toward|towards|as)|considered|qualif(?:y|ies)|accepted|may\s+substitute)\b'
    r'|\bor\s+equivalent\s+(?:internship|academic|research|co-?op)\b', re.I)
#: The posting saying which kinds of experience qualify.
_QUALIFIES_RE = re.compile(
    r'\b(?P<a>internships?|co-?ops?|research|academic|coursework|course\s+work|capstone|'
    r'personal|school|class)\b(?:\s+or\s+\w+)?\s+(?:project\s+)?experience\b'
    r'|\bexperience\b[^.;]{0,50}?\b(?:including|such\s+as|through|via|gained\s+(?:through|in)|'
    r'from|whether)\b[^.;]{0,40}?\b(?P<b>internships?|co-?ops?|research|coursework|academic|'
    r'projects?)\b', re.I)
#: "Professional experience" demanded with no number at all.
_PRO_DEMAND_RE = re.compile(
    r'\b(?:professional|industry|work|full[\s\-]?time|commercial)\s+experience\b', re.I)

_QUALIFY_KIND = (('intern', 'internships'), ('co', 'co-ops'), ('research', 'research'),
                 ('academic', 'academic work'), ('course', 'coursework'),
                 ('capstone', 'projects'), ('personal', 'projects'), ('school', 'coursework'),
                 ('class', 'coursework'), ('project', 'projects'))


def _clip(text, limit=240):
    text = re.sub(r'\s+', ' ', text or '').strip()
    return text if len(text) <= limit else text[:limit].rsplit(' ', 1)[0] + ' …'


def _around(text, match, before=70, after=90):
    """The matched words with a little context, cut at word boundaries."""
    start = max(0, match.start() - before)
    end = min(len(text), match.end() + after)
    if start > 0:
        start = text.find(' ', start, match.start()) + 1 or start
    if end < len(text):
        cut = text.rfind(' ', match.end(), end)
        end = cut if cut > 0 else end
    return _clip(('…' if start > 0 else '') + text[start:end].strip()
                 + ('…' if end < len(text) else ''), 260)


def _mention_quote(mention):
    """The words around the year count, not the whole run-on sentence."""
    sentence = mention['sentence']
    if mention.get('field'):
        return _clip(sentence)
    start = max(0, mention['start'] - 90)
    end = min(len(sentence), mention['end'] + 110)
    return _clip(('…' if start > 0 else '') + sentence[start:end].strip()
                 + ('…' if end < len(sentence) else ''))


def _path_of(mention):
    """'master' / 'bachelor' / 'phd' when the year count belongs to one
    degree's path, else None. The nearest degree word before the number in
    the same clause wins; failing that, one right after it."""
    if mention.get('field'):
        return None
    sentence = mention['sentence']
    head = sentence[:mention['start']]
    cuts = [m.end() for m in _PATH_SPLIT.finditer(head)] + [head.rfind(';') + 1]
    before = list(_PATH_RE.finditer(head[max(cuts):]))
    found = before[-1] if before else _PATH_RE.search(
        sentence[mention['end']:mention['end'] + 40])
    if not found:
        return None
    return next(name for name in ('master', 'bachelor', 'phd') if found.group(name))


def _qualifying(text):
    """``[{kind, quote}]`` for each kind of experience the posting accepts."""
    out, seen = [], set()
    for match in _QUALIFIES_RE.finditer(text):
        raw = (match.group('a') or match.group('b') or '').lower()
        kind = next((label for prefix, label in _QUALIFY_KIND if raw.startswith(prefix)), raw)
        if kind in seen:
            continue
        seen.add(kind)
        out.append({'kind': kind, 'quote': _around(text, match)})
    return out


def candidate_experience():
    """What the candidate has, by kind, from ``Config.EXPERIENCE`` and
    ``Config.PROJECTS`` (#41: a project is never presented as employment)."""
    kinds = {}
    for item in getattr(Config, 'EXPERIENCE', []) or []:
        kind = {'internship': 'internships', 'research': 'research'}.get(
            item.get('employment_type'), item.get('employment_type') or 'other')
        company = (item.get('company') or '').split(',')[0]
        kinds.setdefault(kind, []).append(f"{item.get('title')} — {company}")
    for project in getattr(Config, 'PROJECTS', []) or []:
        if project.get('status') == 'completed':
            kinds.setdefault('projects', []).append(project.get('name'))
    return kinds


def requirement_evidence(title, description, min_chars=None):
    """Can the candidate apply on experience? ``{status, label, reason, ...}``.

    * ``eligible`` -- 0 years, 0-1, 0-2, a master's path with 0 years, or no
      numeric minimum (what qualifies is quoted when the posting says);
    * ``exception`` -- a stated minimum the posting itself relaxes for recent
      graduates or internships: kept for review, with the exception quoted;
    * ``review`` -- a hard 1+ year minimum, or professional experience asked
      for without a number, where the candidate's internships may not count;
    * ``excluded`` -- a hard 2+ year minimum with no alternative the candidate
      meets, whatever the title says (Junior, Associate, Engineer I, MTS);
    * ``unverified`` -- no usable posting text, or figures that contradict
      each other.

    Preferred years never decide the status; they are returned for ranking.
    """
    min_chars = Config.MIN_DESCRIPTION_CHARS if min_chars is None else min_chars
    # Twice: some boards store escaped markup (&lt;div&gt;), which one pass
    # unescapes into tags that a second pass then removes (Verkada).
    body = clean_html(clean_html(description or ''))
    out = {'status': None, 'label': None, 'reason': None, 'required': None,
           'preferred': None, 'alternative': None, 'exception': None,
           'qualifies': [], 'new_grad': None, 'effective_years': None,
           'preferred_years': None}

    def done(status, reason):
        out.update(status=status, label=REQUIREMENT_LABELS[status], reason=reason)
        return out

    if len(body.strip()) < min_chars:
        return done(UNVERIFIED, 'The posting text has not been read, so the experience '
                                'requirement is unverified')
    text = f'{title or ""}. {body}'
    mentions = _year_mentions(text)
    for m in mentions:
        m['path'] = _path_of(m)
    required = [m for m in mentions if not m['preferred'] and m['path'] != 'phd']
    preferred = [m for m in mentions if m['preferred']]
    if preferred:
        pick = min(preferred, key=lambda m: m['years'])
        out['preferred'] = {'years': pick['years'], 'quote': _mention_quote(pick)}
        out['preferred_years'] = pick['years']
    out['qualifies'] = _qualifying(text)
    exception = _EXCEPTION_RE.search(text)
    if exception:
        out['exception'] = _around(text, exception)
    early = _EARLY_CAREER_RE.search(text)
    if early:
        out['new_grad'] = _around(text, early, 40, 60)

    master = [m for m in required if m['path'] == 'master']
    if master and min(m['years'] for m in master) <= 0:
        pick = min(master, key=lambda m: m['years'])
        out['alternative'] = _mention_quote(pick)
        out['required'] = {'years': pick['years'], 'high': pick['high'],
                           'quote': _mention_quote(pick)}
        out['effective_years'] = 0.0
        return done(ELIGIBLE, "A master's degree with no years of experience is accepted; "
                              'you will hold an M.S. in Computer Science')
    # A bachelor's-only path does not bind a candidate who has a master's path.
    applicable = [m for m in required if m['path'] != 'bachelor'] if master else required
    if not applicable:
        demand = next((s for s in sentences(text) if _PRO_DEMAND_RE.search(s)
                       and _REQUIRED_CUE.search(s) and not _PREFERRED_CUE.search(s)), None)
        if demand and not out['qualifies']:
            out['required'] = {'years': None, 'high': None, 'quote': _clip(demand)}
            return done(REVIEW, 'Asks for professional experience without a minimum and does '
                                'not say whether internships or research count')
        if out['qualifies']:
            kinds = ', '.join(q['kind'] for q in out['qualifies'])
            return done(ELIGIBLE, f'No years minimum stated; the posting accepts {kinds}')
        if out['preferred']:
            pick = min(preferred, key=lambda m: m['years'])
            span = (f'{pick["years"]:g}–{pick["high"]:g}' if pick['high']
                    else f'{pick["years"]:g}+')
            return done(ELIGIBLE, f'{span} years preferred, not required — not a barrier')
        if out['new_grad']:
            return done(ELIGIBLE, 'No years minimum stated; the posting describes a '
                                  'new-grad / early-career path')
        return done(ELIGIBLE, 'No years-of-experience minimum stated')

    floor = min(applicable, key=lambda m: m['years'])
    top = max(applicable, key=lambda m: m['years'])
    out['required'] = {'years': floor['years'], 'high': floor['high'],
                       'quote': _mention_quote(floor)}
    out['effective_years'] = floor['years']
    if floor['years'] <= 0 and top['years'] >= 2 and not exception:
        out['required']['conflicting_quote'] = _mention_quote(top)
        return done(UNVERIFIED, f'The posting gives contradictory figures — '
                                f'{floor["years"]:g} years in one place, '
                                f'{top["years"]:g}+ in another')
    if floor['years'] <= 0:
        span = f'0–{floor["high"]:g}' if floor['high'] else '0'
        return done(ELIGIBLE, f'Asks for {span} years — within reach with no full-time '
                              'experience')
    years = floor['years']
    span = f'{years:g}–{floor["high"]:g}' if floor['high'] else f'{years:g}+'
    if exception:
        return done(EXCEPTION, f'Asks for {span} years, but the posting makes an exception '
                               'that may cover you')
    if out['new_grad'] and years >= 2:
        return done(UNVERIFIED, f'Labelled new grad / early career, yet asks for {span} '
                                'years — the posting contradicts itself')
    if years >= 2:
        if out['qualifies']:
            kinds = ', '.join(q['kind'] for q in out['qualifies'])
            return done(REVIEW, f'Hard {span} year minimum; the posting counts {kinds}, '
                                'so check whether yours add up')
        return done(EXCLUDED, f'Hard {span} year minimum with no alternative you meet')
    if out['qualifies']:
        kinds = ', '.join(q['kind'] for q in out['qualifies'])
        return done(EXCEPTION, f'Asks for {span} years and says {kinds} count')
    return done(REVIEW, f'Hard {span} year minimum; whether your internships and research '
                        "count is the employer's call")
