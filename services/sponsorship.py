"""Work-authorization classification with mandatory evidence.

Rules enforced here:
  * A status is only GREEN or RED when the job text (or an explicit feed field)
    states it. Never inferred from the employer's name or reputation.
  * E-Verify / LCA history are employer facts, surfaced as separate notes. They
    do not change the sponsorship status.
  * When nothing is stated, the status is UNKNOWN, not "probably fine".
"""

import re

from config.settings import Config
from services.text_utils import clean_html, find_evidence

GREEN, YELLOW, RED, UNKNOWN = 'green', 'yellow', 'red', 'unknown'

_STATUS_SCORE = {
    GREEN: 100.0,
    YELLOW: 55.0,
    UNKNOWN: 50.0,
    RED: 0.0,
}

_STATUS_LABEL = {
    GREEN: 'Sponsorship appears possible',
    YELLOW: 'Sponsorship position unclear',
    RED: 'Likely blocked',
    UNKNOWN: 'Unable to determine',
}


def assess_sponsorship(title, description, feed_hint=None, source=None):
    """Classify work-authorization compatibility.

    feed_hint: an explicit machine-readable field from a source feed, e.g.
        SimplifyJobs' sponsorship column. Trusted because it is stated data,
        not an inference.
    """
    text = clean_html(f'{title or ""}. {description or ""}')

    hint = (feed_hint or '').strip().lower().replace(' ', '_') if feed_hint else ''
    if hint in ('no_sponsorship', 'does_not_offer_sponsorship', 'no'):
        # A refusal without a word about OPT: review, not a verdict (see
        # _is_hard_block).
        return _result(YELLOW, 'Source feed states no sponsorship; how OPT is treated '
                               'is not stated',
                       f'Feed field: sponsorship = {feed_hint}',
                       source or 'source_feed',
                       matched_text=f'sponsorship = {feed_hint}')
    if hint in ('citizenship_required', 'us_citizenship_required'):
        return _result(RED, 'Source feed states citizenship required',
                       f'Feed field: sponsorship = {feed_hint}',
                       source or 'source_feed',
                       matched_text=f'sponsorship = {feed_hint}')
    if hint in ('offers_sponsorship', 'sponsors', 'yes'):
        return _result(GREEN, 'Source feed states sponsorship offered',
                       f'Feed field: sponsorship = {feed_hint}',
                       source or 'source_feed',
                       matched_text=f'sponsorship = {feed_hint}')

    if not text.strip('. '):
        return _result(UNKNOWN, 'No description available to analyze', None, None)

    result = _classify_text(text)
    everify = find_evidence(text, EVERIFY_PATTERN)
    if everify:
        # Relevant to a STEM OPT extension, but it says nothing about
        # whether this employer sponsors a visa. A note, never a status.
        result['notes'] = [EVERIFY_NOTE]
        result['everify_evidence'] = everify
    return result


#: Recorded as a note only. See `assess_sponsorship`.
EVERIFY_PATTERN = r'\be-?\s?verify\b'
EVERIFY_NOTE = ('Posting says the employer participates in E-Verify: relevant '
                'to a STEM OPT extension, not a statement about sponsorship')


def _is_hard_block(reason, evidence):
    """A blocking match that rules an F-1 / OPT candidate out on its own.

    Citizenship, clearance, citizen/PR-only and export-control rules do; so
    does a sponsorship refusal scoped to the future. A bare "we do not
    sponsor" does not say how OPT is treated (OPT itself needs no employer
    sponsorship), so it is a question for the employer, not a verdict.
    """
    if reason in Config.AUTH_HARD_BLOCK_REASONS:
        return True
    return bool(evidence and re.search(Config.AUTH_FUTURE_SCOPE_PATTERN, evidence, re.I))


def _classify_text(text):
    """Hard RED, then soft refusals as YELLOW, then GREEN, then YELLOW;
    UNKNOWN when none match.

    Every blocking pattern is checked for a hard block before any soft one
    is accepted, so "Sponsorship Available: No ... must be a U.S. citizen"
    reports the citizenship requirement rather than whichever came first.
    """
    soft = None
    for pattern, reason in Config.AUTH_BLOCKING_PATTERNS:
        evidence = find_evidence(text, pattern)
        if not evidence:
            continue
        if _is_hard_block(reason, evidence):
            return _result(RED, reason, evidence, 'job_description',
                           matched_text=_matched(text, pattern))
        soft = soft or (pattern, reason, evidence)
    if soft:
        pattern, reason, evidence = soft
        return _result(YELLOW, f'{reason}; how OPT is treated is not stated', evidence,
                       'job_description', matched_text=_matched(text, pattern))

    for status, patterns in ((GREEN, Config.AUTH_FRIENDLY_PATTERNS),
                             (YELLOW, Config.AUTH_UNCLEAR_PATTERNS)):
        for pattern, reason in patterns:
            evidence = find_evidence(text, pattern)
            if evidence:
                return _result(status, reason, evidence, 'job_description',
                               matched_text=_matched(text, pattern))

    return _result(UNKNOWN, 'Work authorization not mentioned in the posting',
                   None, None)


def _matched(text, pattern):
    """The exact words the pattern matched — "Sponsorship Available: No" —
    so a verdict can quote them rather than only the surrounding sentence."""
    found = re.search(pattern, text, re.I)
    return found.group(0).strip() if found else None


def _result(status, reason, evidence, evidence_source, matched_text=None):
    return {
        'status': status,
        'label': _STATUS_LABEL[status],
        'reason': reason,
        'evidence': evidence,
        'evidence_source': evidence_source,
        'matched_text': matched_text,
        'score': _STATUS_SCORE[status],
        'notes': [],
    }


def employer_notes(is_everify=None, h1b_lca_count=None, match_confidence=None):
    """Employer-level facts, clearly separated from the job's own statement."""
    notes = []
    if is_everify:
        notes.append({
            'fact': 'Employer appears in the USCIS E-Verify participant list',
            'relevance': 'Required for the 24-month STEM OPT extension',
            'confidence': match_confidence,
        })
    if h1b_lca_count:
        notes.append({
            'fact': f'{h1b_lca_count} H-1B LCA filings on record (DOL disclosure data)',
            'relevance': 'Historical sponsorship activity, not a guarantee',
            'confidence': match_confidence,
        })
    return notes
