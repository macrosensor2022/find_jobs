"""What the employer's posting actually says about who it is for.

One extractor for the facts the shortlist classifies on and the change
detector compares: the cohort a posting names, the degree levels it accepts,
its graduation window, its start date or window, the work arrangement (with
any state or commuting restriction) and its work-authorization wording.

Every fact carries a short ``evidence`` excerpt from the posting. Nothing is
inferred: a posting that does not state a fact gets ``None`` for it, and the
comparisons below answer ``None`` ("cannot tell") rather than guess.

Months are ``(year, month)`` tuples internally and ``'YYYY-MM'`` strings in
the stored JSON (``Job.posting_facts``).
"""

import hashlib
import json
import re

from services.text_utils import clean_html, sentences

VERSION = 1

_MONTHS = {
    'jan': 1, 'feb': 2, 'mar': 3, 'apr': 4, 'may': 5, 'jun': 6, 'jul': 7,
    'aug': 8, 'sep': 9, 'oct': 10, 'nov': 11, 'dec': 12,
}
_MONTH_NAMES = ('January', 'February', 'March', 'April', 'May', 'June', 'July',
                'August', 'September', 'October', 'November', 'December')
#: Months a term covers. A Spring graduation is the semester ending Apr-Jun.
_SEASONS = {'spring': (1, 6), 'summer': (6, 8), 'fall': (8, 12), 'autumn': (8, 12),
            'winter': (12, 14)}

#: One term: "December 2026", "Dec. 15, 2026", "Spring 2027", "05/2027",
#: "5/15/2027" or a bare "2027". Years before 2026 are history, not windows.
_TERM = (r'(?:(?P<mon>jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?'
         r'(?:\s+\d{1,2}(?:st|nd|rd|th)?)?,?\s+(?:of\s+)?'
         r'|(?P<season>spring|summer|fall|autumn|winter)(?:\s+semester|\s+term)?,?\s+(?:of\s+)?'
         r'|(?P<mm>\d{1,2})/(?:\d{1,2}/)?)?'
         r'(?P<year>20[2-3]\d)\b')
_TERM_RE = re.compile(_TERM, re.I)
#: The same term without group names, for patterns that use it twice.
_TERM_PLAIN = re.sub(r'\?P<\w+>', '', _TERM)

_RANGE_JOIN = re.compile(r'^\s*(?:-|–|—|to|through|thru|until|and)\s*$', re.I)
_BETWEEN = re.compile(r'\b(?:between|from)\s*$', re.I)
_BY = re.compile(r'\b(?:by|no\s+later\s+than|before|prior\s+to|on\s+or\s+before|not\s+later\s+than)\s*$', re.I)
_AFTER = re.compile(r'\b(?:after|on\s+or\s+after|no\s+earlier\s+than|beginning|starting)\s*$', re.I)

_GRAD_CUE = re.compile(
    r'\b(?:graduat\w*|grads?|class\s+of|degree\s+(?:completion|conferral|conferred)|'
    r'complet\w+\s+(?:of\s+)?(?:your|their|a|the)?\s*(?:degree|studies|program)|'
    r'cohort)\b', re.I)
_START_CUE = re.compile(
    r'\b(?:start(?:ing)?\s+dates?|start(?:s|ing)?\s+(?:in|on|from|between|by|no\s+later\s+than)|'
    r'(?:able|available|ready)\s+to\s+(?:start|begin|join)|begin(?:s|ning)?\s+(?:in|on|between)|'
    r'anticipated\s+start|expected\s+start|program\s+(?:starts?|begins?)|'
    r'intends?\s+to\s+fill\s+(?:this|the)\s+(?:position|role)\s+by|join(?:ing)?\s+us\s+(?:in|on))\b',
    re.I)
#: "Summer 2027 start", "2027 start date": the term sits before the word.
_TERM_THEN_START = re.compile(_TERM + r'\s+(?:start|starts|start\s+dates?)\b', re.I)
_MANDATORY = re.compile(r'\b(?:must|required|requires|need\s+to|needs\s+to|expected\s+to|'
                        r'mandatory|only)\b', re.I)

#: Spelled-out levels are case-insensitive; abbreviations are matched only in
#: their written forms ("BS", "B.S.", "MS"), because "be", "ba" and "ms" are
#: also ordinary words.
_DEGREE = {
    'bachelor': re.compile(r"(?i:\b(?:bachelor'?s?|undergraduate)\b)|\b(?:B\.?S\.?c?|B\.A\.|BA|B\.E\.|B\.?Tech)\b(?!\s*/\s*M)"),
    'master': re.compile(r"(?i:\b(?:master'?s?|graduate\s+students?)\b)|\b(?:M\.?S\.?c?|M\.S\.|M\.?Eng|M\.?Tech)\b"),
    'phd': re.compile(r'(?i:\b(?:ph\.?\s?d\.?|doctoral|doctorate)\b)'),
}
_DEGREE_CONTEXT = re.compile(
    r'\b(?:degree|pursuing|graduat\w*|candidates?|students?|program|enrolled|holders?|'
    r'b\.?s\.?\s*/\s*m\.?s|bs\s*/\s*ms)\b', re.I)
_BS_MS = re.compile(r"\b(?:b\.?s\.?|bachelor'?s?)\s*(?:/|or|,)\s*(?:m\.?s\.?|master'?s?)\b|"
                    r"\b(?:bachelor'?s?|b\.?s\.?)\s+(?:degree\s+)?or\s+(?:higher|above|equivalent|advanced)\b|"
                    r"\b(?:bachelor'?s?|master'?s?)\s+or\s+(?:ph\.?d|doctoral)", re.I)
_CURRENT_BACHELOR = re.compile(
    r'\b(?:currently\s+(?:pursuing|enrolled\s+in)\s+(?:a\s+|an\s+)?(?:bachelor|undergraduate)|'
    r'undergraduate\s+students?\s+only|bachelor\'?s?\s+(?:degree\s+)?candidates\s+only)', re.I)
_PHD_ONLY = re.compile(r'\b(?:ph\.?\s?d\.?|doctoral)\s+(?:degree\s+)?(?:is\s+)?required\b|'
                       r'\bcurrently\s+pursuing\s+a\s+ph\.?\s?d', re.I)

# --- Work arrangement ----------------------------------------------------------
_STATES = {
    'AL': 'alabama', 'AK': 'alaska', 'AZ': 'arizona', 'AR': 'arkansas', 'CA': 'california',
    'CO': 'colorado', 'CT': 'connecticut', 'DE': 'delaware', 'FL': 'florida', 'GA': 'georgia',
    'HI': 'hawaii', 'ID': 'idaho', 'IL': 'illinois', 'IN': 'indiana', 'IA': 'iowa',
    'KS': 'kansas', 'KY': 'kentucky', 'LA': 'louisiana', 'ME': 'maine', 'MD': 'maryland',
    'MA': 'massachusetts', 'MI': 'michigan', 'MN': 'minnesota', 'MS': 'mississippi',
    'MO': 'missouri', 'MT': 'montana', 'NE': 'nebraska', 'NV': 'nevada', 'NH': 'new hampshire',
    'NJ': 'new jersey', 'NM': 'new mexico', 'NY': 'new york', 'NC': 'north carolina',
    'ND': 'north dakota', 'OH': 'ohio', 'OK': 'oklahoma', 'OR': 'oregon', 'PA': 'pennsylvania',
    'RI': 'rhode island', 'SC': 'south carolina', 'SD': 'south dakota', 'TN': 'tennessee',
    'TX': 'texas', 'UT': 'utah', 'VT': 'vermont', 'VA': 'virginia', 'WA': 'washington',
    'WV': 'west virginia', 'WI': 'wisconsin', 'WY': 'wyoming', 'DC': 'district of columbia',
}
_NAME_TO_CODE = {name: code for code, name in _STATES.items()}
_STATE_NAME_RE = re.compile(r'\b(' + '|'.join(sorted(map(re.escape, _NAME_TO_CODE), key=len, reverse=True)) + r')\b', re.I)
#: Upper-case codes only: "IN", "ME", "OR" in running text are words.
_STATE_CODE_RE = re.compile(r'\b(' + '|'.join(_STATES) + r')\b')

_REMOTE = re.compile(r'\b(?:remote|work\s+from\s+home|wfh|distributed\s+team|telecommut\w*)\b', re.I)
_HYBRID = re.compile(r'\bhybrid\b|\b\d\s*(?:days?|x)\s*(?:per|a|/)\s*week\s+(?:in|at)\s+(?:the\s+|our\s+)?office\b', re.I)
#: A body sentence that says the role itself is remote, not "remote tools".
_REMOTE_ROLE = re.compile(
    r'\b(?:(?:fully|100%|completely)\s+remote|remote[\s\-](?:first|only)|'
    r'(?:is|be)\s+(?:a\s+)?(?:fully\s+)?remote\s+(?:position|role|job|opportunity)|'
    r'remote\s+\(?(?:us|usa|u\.s\.|united\s+states)\)?\s*(?:role|position|job|based|$|\.)|'
    r'work\s+remotely\s+from\s+anywhere\s+in\s+the\s+(?:us|u\.s\.|united\s+states))', re.I)
_ONSITE = re.compile(r'\b(?:on[\s\-]?site|in[\s\-]office|in[\s\-]person)\b', re.I)
#: "must reside in one of the following states: ...", "remote within NC, OH".
_ALLOWED_STATES = re.compile(
    r'\b(?:(?:must|required\s+to)\s+(?:reside|live|be\s+(?:based|located))\s+in|'
    r'(?:open|available)\s+(?:only\s+)?to\s+(?:candidates|applicants|residents)\s+(?:located|residing|based)\s+in|'
    r'(?:remote|hire|hiring)\s+(?:only\s+)?(?:within|in)\s+(?:the\s+following\s+states|these\s+states)|'
    r'(?:residents?\s+of|located\s+in)\s+the\s+following\s+states|'
    r'remote\s*\((?=[^)]*\b[A-Z]{2}\b))'
    r'(?:\s+(?:one\s+of\s+)?the\s+following\s+states)?\s*:?\s*', re.I)
#: "we are unable to hire in AK, HI", "not available to residents of Colorado".
_EXCLUDED_STATES = re.compile(
    r'\b(?:(?:unable|not\s+able)\s+to\s+(?:hire|employ|consider)\s+(?:candidates\s+|residents\s+|employees\s+)?'
    r'(?:in|from|who\s+(?:live|reside)\s+in)|not\s+(?:available|open)\s+(?:to|for)\s+'
    r'(?:residents|candidates|applicants)\s+(?:of|in|located\s+in)|excluding(?:\s+the\s+states\s+of)?|'
    r'cannot\s+(?:hire|employ)\s+in)'
    r'(?:\s+the\s+following\s+states)?\s*:?\s*', re.I)
_COMMUTE = re.compile(
    r'\b(?:(?:commut\w+|commuting)\s+(?:distance|to|from)|within\s+\d+\s+miles\s+of|'
    r'(?:reside|live|located)\s+(?:within|near)\s+(?:commuting\s+distance|\d+\s+miles)|'
    r'(?:\d|one|two|three|four)\s+days?\s+(?:per|a|each|/)\s+week\s+(?:in|at|from)\s+(?:the\s+|our\s+|an?\s+)?'
    r'(?:\w+\s+)?office|report\s+to\s+(?:the|our|an?)\s+(?:\w+\s+)?office|'
    r'relocat\w+\s+(?:is\s+)?required)', re.I)

_AUTH_SENTENCE = re.compile(
    r'\b(?:sponsor\w*|visa|work\s+authori[sz]\w*|authori[sz]ed\s+to\s+work|employment\s+authori[sz]\w*|'
    r'immigration|OPT|CPT|F-1|STEM\s+OPT|citizens?(?:hip)?|green\s+card|permanent\s+resident|'
    r'security\s+clearance|e-?verify|i-?983|export\s+control|itar)\b')


# ---------------------------------------------------------------------------
# Terms and windows
# ---------------------------------------------------------------------------

def _term(match):
    """``(first_month, last_month, precision, text)`` for a ``_TERM_RE`` match,
    or None for a year we do not treat as a window (before 2026)."""
    year = int(match.group('year'))
    if year < 2026:
        return None
    text = match.group(0).strip()
    if match.group('mon'):
        month = _MONTHS[match.group('mon')[:3].lower()]
        return (year, month), (year, month), 'month', text
    if match.group('mm'):
        month = int(match.group('mm'))
        if 1 <= month <= 12:
            return (year, month), (year, month), 'month', text
        return None
    if match.group('season'):
        first, last = _SEASONS[match.group('season').lower()]
        end = (year + 1, last - 12) if last > 12 else (year, last)
        return (year, first), end, 'season', text
    return (year, 1), (year, 12), 'year', text


def _fmt(month):
    return f'{month[0]:04d}-{month[1]:02d}' if month else None


def _parse(value):
    if not value:
        return None
    try:
        year, month = str(value)[:7].split('-')
        return int(year), int(month)
    except ValueError:
        return None


def label_month(value):
    month = _parse(value) if isinstance(value, str) else value
    return f'{_MONTH_NAMES[month[1] - 1]} {month[0]}' if month else None


def _windows_in(span):
    """Windows a span states: ranges, "by X", "after X", or a list of terms.

    Returns ``[(start, end, precision, text)]`` where start/end may be None
    for an open side.
    """
    found = [(m, _term(m)) for m in _TERM_RE.finditer(span)]
    found = [(m, t) for m, t in found if t]
    out, used = [], set()
    for i, (match, term) in enumerate(found):
        if i in used:
            continue
        before = span[max(0, match.start() - 24):match.start()]
        if i + 1 < len(found):
            nxt, nterm = found[i + 1]
            if _RANGE_JOIN.match(span[match.end():nxt.start()]):
                # "December 2026 - May 2027"; "between Dec and May 2027"
                # reads as a range only when it is joined.
                start = term[0]
                if term[2] == 'month' and not re.search(r'20\d\d', match.group(0)):
                    start = (nterm[0][0], term[0][1])
                out.append((start, nterm[1], 'range' if 'year' not in (term[2], nterm[2]) else 'year',
                            span[match.start():nxt.end()].strip()))
                used.update({i, i + 1})
                continue
        if _BY.search(before):
            out.append((None, term[1], term[2], (before.strip().split()[-1] + ' ' + term[3]).strip()))
        elif _AFTER.search(before):
            out.append((term[0], None, term[2], (before.strip().split()[-1] + ' ' + term[3]).strip()))
        else:
            out.append(term)
        used.add(i)
    return out


#: Range joins inside a span: "Dec 2026 - Jun 2027". Month names with no year
#: of their own ("between December and May 2027") are rare enough to skip.
def _includes(window, month):
    start, end, precision, _ = window
    if precision == 'year':
        return None                     # "2027 graduates": the month is not stated
    return (start is None or start <= month) and (end is None or end >= month)


def _sentence_spans(text):
    for sentence in sentences(text, min_len=4, max_len=600):
        yield sentence


def _cue_spans(text, cue, before=28, after=150):
    """``(span, sentence)`` around each cue, clipped to its sentence."""
    for sentence in _sentence_spans(text):
        for match in cue.finditer(sentence):
            lo = max(0, match.start() - before)
            hi = min(len(sentence), match.end() + after)
            yield sentence[lo:hi], sentence


def _excerpt(sentence, limit=220):
    sentence = (sentence or '').strip()
    return sentence if len(sentence) <= limit else sentence[:limit].rsplit(' ', 1)[0] + ' …'


# ---------------------------------------------------------------------------
# Extractors
# ---------------------------------------------------------------------------

def graduation_window(title, text):
    """The graduation window the posting states, or None."""
    windows, evidence = [], None
    for source in (title or '', text or ''):
        for span, sentence in _cue_spans(source, _GRAD_CUE):
            found = _windows_in(span)
            if found:
                windows.extend(found)
                evidence = evidence or _excerpt(sentence)
        if windows:
            break
    if not windows:
        return None
    return {
        'windows': [{'start': _fmt(s), 'end': _fmt(e), 'precision': p, 'text': t}
                    for s, e, p, t in windows[:4]],
        'evidence': evidence,
    }


def start_window(title, text):
    """The start date or window the posting states, or None."""
    windows, evidence, mandatory = [], None, False
    for source in (title or '', text or ''):
        for match in _TERM_THEN_START.finditer(source):
            term = _term(match)
            if term:
                windows.append(term)
                sentence = next((s for s in _sentence_spans(source) if match.group(0) in s), match.group(0))
                evidence = evidence or _excerpt(sentence)
        for span, sentence in _cue_spans(source, _START_CUE, before=0, after=90):
            found = _windows_in(span)
            if found:
                windows.extend(found)
                evidence = evidence or _excerpt(sentence)
                mandatory = mandatory or bool(_MANDATORY.search(sentence))
        if windows:
            break
    if not windows:
        return None
    return {
        'windows': [{'start': _fmt(s), 'end': _fmt(e), 'precision': p, 'text': t}
                    for s, e, p, t in windows[:4]],
        'mandatory': mandatory,
        'evidence': evidence,
    }


def degree_levels(title, text):
    """Degree levels the posting names in a degree/eligibility context."""
    blob = f'{title or ""}. {text or ""}'
    levels, evidence = set(), None
    for sentence in _sentence_spans(blob):
        if not _DEGREE_CONTEXT.search(sentence):
            continue
        hit = {name for name, pattern in _DEGREE.items() if pattern.search(sentence)}
        if hit:
            levels |= hit
            evidence = evidence or _excerpt(sentence)
    if not levels and not _CURRENT_BACHELOR.search(blob):
        return None
    current = _CURRENT_BACHELOR.search(blob)
    phd_only = _PHD_ONLY.search(blob)
    return {
        'levels': sorted(levels),
        'or_higher': bool(_BS_MS.search(blob)),
        'current_bachelor_only': bool(current),
        'phd_required': bool(phd_only) and 'master' not in levels,
        'evidence': _excerpt(current.string[max(0, current.start() - 60):current.end() + 80])
        if current and not evidence else evidence,
    }


def _states_in(span):
    codes = []
    for match in _STATE_NAME_RE.finditer(span):
        codes.append(_NAME_TO_CODE[match.group(1).lower()])
    for match in _STATE_CODE_RE.finditer(span):
        codes.append(match.group(1))
    return sorted(set(codes))


def _state_list_after(sentence, match):
    """States named right after a restriction cue, up to the sentence end."""
    tail = sentence[match.end():match.end() + 400]
    tail = re.split(r'\.\s|;|\n', tail, maxsplit=1)[0]
    return _states_in(tail)


def work_arrangement(title, text, location=None, remote_type=None):
    """Remote / hybrid / onsite with any state or commuting restriction.

    ``maine`` answers "could I do this from Maine?" for a remote role:
    ``eligible`` / ``not_eligible`` only when the posting names states,
    otherwise ``unknown``. It is ``None`` for a role that is not remote.
    """
    blob = f'{title or ""}. {location or ""}. {text or ""}'
    kind = (remote_type or '').lower() or None
    if kind in (None, 'unknown'):
        loc = f'{title or ""} {location or ""}'
        if _HYBRID.search(loc):
            kind = 'hybrid'
        elif _REMOTE.search(loc):
            kind = 'remote'
        elif _ONSITE.search(loc):
            kind = 'onsite'
        elif _HYBRID.search(text or ''):
            kind = 'hybrid'
        elif _REMOTE_ROLE.search(text or ''):
            kind = 'remote'
        else:
            kind = None
    allowed, excluded, commute, evidence = None, None, None, []
    for sentence in _sentence_spans(blob):
        if allowed is None:
            match = _ALLOWED_STATES.search(sentence)
            if match:
                states = _state_list_after(sentence, match)
                if states:
                    allowed = states
                    evidence.append(_excerpt(sentence))
        if excluded is None:
            match = _EXCLUDED_STATES.search(sentence)
            if match:
                states = _state_list_after(sentence, match)
                if states:
                    excluded = states
                    evidence.append(_excerpt(sentence))
        if commute is None:
            match = _COMMUTE.search(sentence)
            if match:
                commute = _excerpt(sentence)
    if kind == 'remote':
        if allowed:
            maine = 'eligible' if 'ME' in allowed else 'not_eligible'
        elif excluded:
            maine = 'not_eligible' if 'ME' in excluded else 'eligible'
        else:
            maine = 'unknown'
        if commute and maine != 'not_eligible':
            maine = 'unknown'
    else:
        maine = None
    if not (kind or allowed or excluded or commute):
        return None
    return {
        'type': kind,
        'allowed_states': allowed,
        'excluded_states': excluded,
        'commute': commute,
        'maine': maine,
        'evidence': evidence[0] if evidence else commute,
    }


def authorization_wording(text):
    """Up to four sentences about sponsorship / work authorization, verbatim."""
    found = []
    for sentence in _sentence_spans(text or ''):
        if _AUTH_SENTENCE.search(sentence):
            excerpt = _excerpt(sentence, 300)
            if excerpt not in found:
                found.append(excerpt)
        if len(found) >= 4:
            break
    if not found:
        return None
    digest = hashlib.sha1(' '.join(_normal(s) for s in found).encode('utf-8')).hexdigest()[:12]
    return {'excerpts': found, 'digest': digest}


def cohort(title, text, grad=None, start=None):
    """The cohort a posting names: "December 2026 Grads", "New Grad 2027"."""
    for source in (title or '', text or ''):
        match = re.search(
            r'(?:' + _TERM_PLAIN + r')\s*(?:new\s+)?(?:college\s+|university\s+)?'
            r'(?:grads?|graduates?|graduating\s+class|cohort|start|hires?)\b'
            r'|\b(?:new\s+(?:college\s+)?grad(?:uate)?s?|university\s+grad(?:uate)?s?|'
            r'early\s+career|class\s+of|graduate\s+program)\s*[\-–(,:]?\s*(?:' + _TERM_PLAIN + r')',
            source, re.I)
        if match:
            years = sorted({int(y) for y in re.findall(r'20[2-3]\d', match.group(0))})
            if years and years[0] >= 2026:
                sentence = next((s for s in _sentence_spans(source) if match.group(0) in s),
                                match.group(0))
                return {'label': match.group(0).strip(' -–(,:'), 'years': years,
                        'evidence': _excerpt(sentence)}
    return None


def _normal(text):
    return re.sub(r'\s+', ' ', (text or '').lower()).strip()


def extract(title, description, location=None, remote_type=None):
    """Every fact, as a JSON-ready dict (``Job.posting_facts``)."""
    text = clean_html(description or '')
    title = title or ''
    grad = graduation_window(title, text)
    start = start_window(title, text)
    return {
        'version': VERSION,
        'cohort': cohort(title, text),
        'degree': degree_levels(title, text),
        'graduation_window': grad,
        'start_window': start,
        'work_arrangement': work_arrangement(title, text, location, remote_type),
        'authorization': authorization_wording(text),
    }


def load(job):
    """The stored facts for a job, extracting them when absent or outdated."""
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    raw = get('posting_facts')
    if raw:
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
            if isinstance(data, dict) and data.get('version') == VERSION:
                return data
        except (TypeError, ValueError):
            pass
    return extract(get('title'), get('description'), get('location'), get('remote_type'))


# ---------------------------------------------------------------------------
# Decisions against the candidate
# ---------------------------------------------------------------------------

def graduation_fit(facts, grad):
    """``(state, reason, evidence)``: ``includes`` / ``earlier`` / ``later`` /
    ``unclear`` / None when no window is stated. ``grad`` is ``(year, month)``."""
    window = (facts or {}).get('graduation_window')
    if not window or not grad:
        return None
    results, texts = [], []
    for item in window['windows']:
        w = (_parse(item['start']), _parse(item['end']), item['precision'], item['text'])
        results.append((_includes(w, grad), w))
        texts.append(item['text'])
    stated = ', '.join(texts)
    grad_label = label_month(grad)
    if any(r is True for r, _ in results):
        return 'includes', f'Graduation window ({stated}) includes your {grad_label} graduation', window['evidence']
    if all(r is False for r, _ in results):
        if all(w[1] is not None and w[1] < grad for _, w in results):
            return ('earlier', f'Graduation window ({stated}) closes before your {grad_label} graduation',
                    window['evidence'])
        if all(w[0] is not None and w[0] > grad for _, w in results):
            return ('later', f'Later cohort: graduation window ({stated}) opens after your '
                             f'{grad_label} graduation', window['evidence'])
        return 'unclear', f'Graduation window ({stated}) does not clearly include {grad_label}', window['evidence']
    years = {w[0][0] for _, w in results if w[0]}
    if years and max(years) < grad[0]:
        return 'earlier', f'Cohort named for {stated} graduates; you graduate {grad_label}', window['evidence']
    if years and min(years) > grad[0]:
        return 'later', f'Later cohort ({stated}); you graduate {grad_label}', window['evidence']
    return 'unclear', f'Graduation stated only as {stated}; the month is not given', window['evidence']


def start_fit(facts, earliest):
    """``(state, reason, evidence)``: ``supports`` / ``conflict`` / ``unclear`` /
    None when no start is stated. ``earliest`` is ``(year, month)``."""
    window = (facts or {}).get('start_window')
    if not window or not earliest:
        return None
    stated = ', '.join(item['text'] for item in window['windows'])
    ends, unclear = [], False
    for item in window['windows']:
        start, end = _parse(item['start']), _parse(item['end'])
        if item['precision'] == 'year':
            if end and end < earliest:
                ends.append(end)
            else:
                unclear = True
            continue
        if end is None or end >= earliest:
            return ('supports', f'Stated start ({stated}) allows a {label_month(earliest)} start',
                    window['evidence'])
        ends.append(end)
    if ends and not unclear:
        return ('conflict', f'Stated start ({stated}) is before your earliest start, '
                            f'{label_month(earliest)}', window['evidence'])
    return 'unclear', f'Start stated only as {stated}; the month is not given', window['evidence']


def degree_fit(facts, held=('master', 'bachelor')):
    """``(state, reason, evidence)``: ``fits`` / ``conflict`` / ``unclear`` /
    ``not_stated``. The candidate will hold an M.S. (and holds a bachelor's)."""
    degree = (facts or {}).get('degree')
    if not degree:
        return 'not_stated', 'No degree level stated', None
    if degree.get('current_bachelor_only'):
        return 'conflict', "Open only to current bachelor's students; you will hold an M.S.", degree.get('evidence')
    if degree.get('phd_required'):
        return 'conflict', 'Requires a PhD', degree.get('evidence')
    levels = set(degree.get('levels') or [])
    if 'master' in levels or degree.get('or_higher'):
        return 'fits', "Accepts master's graduates", degree.get('evidence')
    if levels == {'bachelor'}:
        return 'unclear', "Names a bachelor's degree only; confirm master's graduates are eligible", degree.get('evidence')
    return 'unclear', 'Degree levels named: ' + ', '.join(sorted(levels)), degree.get('evidence')


def material_view(facts):
    """The comparable form of the facts the change detector tracks."""
    facts = facts or {}

    def windows(name):
        data = facts.get(name) or {}
        return ' | '.join(sorted(i['text'].lower() for i in data.get('windows') or [])) or None

    arrangement = facts.get('work_arrangement') or {}
    auth = facts.get('authorization') or {}
    return {
        'cohort': ((facts.get('cohort') or {}).get('label') or '').lower() or None,
        'graduation_window': windows('graduation_window'),
        'start_window': windows('start_window'),
        'work_arrangement': json.dumps({k: arrangement.get(k) for k in
                                        ('type', 'allowed_states', 'excluded_states')},
                                       sort_keys=True) if arrangement else None,
        'authorization': auth.get('digest'),
    }
