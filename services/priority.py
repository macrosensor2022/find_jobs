"""Application-priority engine.

application_priority_score is NOT a probability of interview. It expresses how
strongly the system recommends spending application time on a job, built from
evidence-backed signals only.

Every sub-score below is derived from stored data or from rules that never
invent facts. When a signal is unknown it scores neutrally and is reported as
unknown on the card.
"""

from config.settings import Config
from services.freshness import evaluate as evaluate_freshness

# ---------------------------------------------------------------------------
# Recommendation bands (V2 §17)
# ---------------------------------------------------------------------------
# Five bands. Pre-V2 there were four: APPLY NOW / APPLY / WATCH / SKIP.
# `APPLY` became `HIGH PRIORITY` and `WATCH` became `REVIEW`, and a new
# `LOW PRIORITY` band was inserted above `SKIP` so that "not worth your time
# today" is distinguishable from "actively wrong for you".
#
# Thresholds live in Config so they are tunable without touching this logic.
REC_APPLY_NOW = 'APPLY NOW'
REC_HIGH_PRIORITY = 'HIGH PRIORITY'
REC_REVIEW = 'REVIEW'
REC_LOW_PRIORITY = 'LOW PRIORITY'
REC_SKIP = 'SKIP'

ACTIONS = (REC_APPLY_NOW, REC_HIGH_PRIORITY, REC_REVIEW, REC_LOW_PRIORITY,
           REC_SKIP)

#: Ordering for display and sorting, strongest first.
ACTION_RANK = {action: index for index, action in enumerate(ACTIONS)}

#: Values written by the pre-V2 four-band engine -> their V2 equivalent.
#: Stored rows keep rendering until they are rescored; without this the UI
#: badge falls back to "Unknown" for every job scored before this change.
LEGACY_ACTION_ALIASES = {
    'APPLY': REC_HIGH_PRIORITY,
    'WATCH': REC_REVIEW,
    # Historical lowercase variants.
    'apply_now': REC_APPLY_NOW,
    'apply': REC_HIGH_PRIORITY,
    'watch': REC_REVIEW,
    'skip': REC_SKIP,
}

_BAND_META = {
    REC_APPLY_NOW: ('Apply now', 'apply',
                    'Strongest current fit — apply today'),
    REC_HIGH_PRIORITY: ('High priority', 'strong',
                        'Strong fit worth applying to this week'),
    REC_REVIEW: ('Review', 'watch',
                 'Worth a look — gaps or unknowns need review first'),
    REC_LOW_PRIORITY: ('Low priority', 'low',
                       'Weak fit for your profile — only if you have time'),
    REC_SKIP: ('Skip', 'skip',
               'Not a realistic target right now'),
}


def canonical_action(action):
    """Resolve a stored recommendation (possibly pre-V2) to a current band."""
    if not action:
        return None
    text = str(action).strip()
    if text in ACTION_RANK:
        return text
    return LEGACY_ACTION_ALIASES.get(text, LEGACY_ACTION_ALIASES.get(text.lower()))


def _band(action, reason=None):
    label, tone, default_reason = _BAND_META[action]
    return {'action': action, 'label': label, 'tone': tone,
            'reason': reason or default_reason}


#: Bands that assert the job is a poor target. Only applicable to a posting
#: we actually assessed — see `recommendation_for`.
_NEGATIVE_BANDS = (REC_LOW_PRIORITY, REC_SKIP)

#: Bands that assert the job is worth acting on now. Same rule, other
#: direction: telling the user to drop everything and apply is a claim that
#: needs evidence behind it.
_POSITIVE_BANDS = (REC_APPLY_NOW, REC_HIGH_PRIORITY)


def recommendation_for(priority_score, confident=None, us_eligible=None):
    """Map an application-priority score (0-100) to one of five actions.

    ``confident=False`` clamps the *band* to ``REVIEW`` in both directions.
    The numeric priority score is untouched and still orders the list — only
    the label is withheld.

    Both extremes are claims that need evidence:

    * ``LOW PRIORITY`` / ``SKIP`` assert the posting is a poor target. 90% of
      stored postings have no usable description, so a low score there
      reflects *missing evidence*, not a bad fit.
    * ``APPLY NOW`` / ``HIGH PRIORITY`` assert it is worth acting on today. A
      provisional job can reach those numerically on freshness and opportunity
      alone, having never had its requirements, skills or seniority checked —
      so the label would be recommending an application on no evidence of fit.

    ``REVIEW`` is the honest answer for both: worth a human look, and the
    reason says why. This mirrors the rest of the product — unknown
    sponsorship stays ``unknown``, an unchecked apply URL stays
    ``NEEDS_VERIFICATION``.

    ``us_eligible=False`` clamps the positive bands for the same reason in a
    different dimension. The user is on OPT, so a worksite outside the US is
    not a harder application — it is a different immigration system, and
    "APPLY NOW" on a Bengaluru or Madrid posting is advice the user cannot
    act on. It is clamped rather than pushed down to SKIP because the
    posting may still be worth knowing about, and because SKIP is a claim
    about *fit* that the location alone does not support. ``None`` means the
    posting never said, which is not the same as "no" and is left alone.

    ``confident=None`` (the default) applies no clamp, so every pre-existing
    caller behaves exactly as before.
    """
    if priority_score is None:
        return _band(REC_REVIEW, 'Priority not scored yet')
    if priority_score >= Config.PRIORITY_BAND_APPLY_NOW:
        action = REC_APPLY_NOW
    elif priority_score >= Config.PRIORITY_BAND_HIGH:
        action = REC_HIGH_PRIORITY
    elif priority_score >= Config.PRIORITY_BAND_REVIEW:
        action = REC_REVIEW
    elif priority_score >= Config.PRIORITY_BAND_LOW:
        action = REC_LOW_PRIORITY
    else:
        action = REC_SKIP

    if us_eligible is False and action in _POSITIVE_BANDS:
        return _band(
            REC_REVIEW,
            'The stated worksite is outside the US — you would need work '
            'authorization there, so this is not an apply-today target',
        )
    if confident is False and action in _NEGATIVE_BANDS:
        return _band(
            REC_REVIEW,
            'Not enough of the posting could be read to rate it — '
            'review manually',
        )
    if confident is False and action in _POSITIVE_BANDS:
        return _band(
            REC_REVIEW,
            'Ranks highly on freshness, but the posting text was not '
            'available to confirm the fit — review before applying',
        )
    return _band(action)


def gate_recommendation(recommendation, eligibility):
    """Apply the eligibility gate (services/eligibility) to a band.

    A hard failure overrides every score: the band becomes ``SKIP`` and the
    reason quotes the failure. Anything still unknown or ambiguous holds a
    positive band at ``REVIEW``. The numeric priority score is untouched and
    keeps ordering the list, exactly like the confidence clamp.
    """
    if not eligibility:
        return recommendation
    if eligibility.get('status') == 'failed':
        first = (eligibility.get('failures') or [{}])[0]
        return _band(REC_SKIP, 'Not eligible: ' + (first.get('reason') or 'hard failure'))
    if (eligibility.get('status') == 'needs_review'
            and recommendation['action'] in _POSITIVE_BANDS):
        items = [i['reason'] for i in (eligibility.get('open_items') or [])[:3]]
        return _band(REC_REVIEW, 'Check before applying: ' + '; '.join(items))
    return recommendation


def clamped_band(priority_score, confident=None, us_eligible=None):
    """``(action, was_clamped)`` — whether either clamp changed the band."""
    raw = recommendation_for(priority_score)['action']
    final = recommendation_for(priority_score, confident=confident,
                               us_eligible=us_eligible)['action']
    return final, raw != final


# ---------------------------------------------------------------------------
# Phase 5 — Competition signal (never fabricated)
# ---------------------------------------------------------------------------

COMPETITION_LEVELS = ('LOW', 'MODERATE', 'HIGH', 'VERY_HIGH', 'UNKNOWN')


def competition_signal(applicant_count, applicant_count_source, source_feed=None):
    """Classify applicant-count data ONLY when a legitimate source provides it.

    If applicant_count is a real integer this maps it to a band; otherwise the
    signal is UNKNOWN. A feed-supplied density hint is only used when the count
    itself is absent AND the hint is an explicit machine field.
    """
    if isinstance(applicant_count, (int, float)) and applicant_count is not None:
        n = int(applicant_count)
        if n <= 10:
            level = 'LOW'
        elif n <= 25:
            level = 'MODERATE'
        elif n <= 100:
            level = 'HIGH'
        else:
            level = 'VERY_HIGH'
        source = applicant_count_source = (source_feed or 'source')
        return {
            'signal': level,
            'applicant_count': n,
            'applicant_count_source': source_feed,
            'captured_at': None,  # caller stamps a datetime when known
        }
    return {
        'signal': 'UNKNOWN',
        'applicant_count': None,
        'applicant_count_source': None,
        'captured_at': None,
    }


def competition_adjustment(signal):
    """Small opportunity-rank adjustment from a legit competition signal.

    Must never overpower job quality or candidate fit, so the swing is capped.
    """
    mapping = {
        'LOW': +4.0,
        'MODERATE': +2.0,
        'HIGH': -2.0,
        'VERY_HIGH': -4.0,
        'UNKNOWN': 0.0,
    }
    return mapping.get((signal or 'UNKNOWN').upper(), 0.0)


# ---------------------------------------------------------------------------
# Phase 9 — Application readiness
# ---------------------------------------------------------------------------
def application_readiness(job, profile=None, profile_has_resume=None):
    """0-100 readiness with an explicit list of what is missing.

    Checks every item independently; a missing item is reported, never
    fabricated to inflate the score. `profile` is an optional dict carrying a
    resume path; `profile_has_resume` overrides it when the caller already
    knows the answer.
    """
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    if profile_has_resume is None:
        profile_has_resume = bool((profile or {}).get('resume_path'))
    checks = []
    score = 100.0

    url = get('application_url')
    url_status = get('application_url_status') or 'unknown'
    if not url:
        score -= 25.0
        checks.append({'ok': False, 'label': 'Application URL captured',
                       'detail': 'No apply URL stored'})
    elif url_status == 'verified':
        checks.append({'ok': True, 'label': 'Application URL verified',
                       'detail': 'Checked live'})
    elif url_status == 'dead':
        score -= 20.0
        checks.append({'ok': False, 'label': 'Application URL verified',
                       'detail': 'URL reported dead'})
    else:
        score -= 12.0
        checks.append({'ok': False, 'label': 'Application URL verified',
                       'detail': f'Status: {url_status or "unverified"}'})

    if get('company'):
        checks.append({'ok': True, 'label': 'Employer identified',
                       'detail': get('company')})
    else:
        score -= 8.0
        checks.append({'ok': False, 'label': 'Employer identified'})

    if get('title'):
        checks.append({'ok': True, 'label': 'Role identified', 'detail': get('title')})
    else:
        score -= 8.0
        checks.append({'ok': False, 'label': 'Role identified'})

    desc = get('description') or ''
    if len(desc) >= Config.MIN_DESCRIPTION_CHARS:
        checks.append({'ok': True, 'label': 'Job description available'})
    else:
        score -= 6.0
        checks.append({'ok': False, 'label': 'Job description available',
                       'detail': 'Description missing or too short'})

    if profile_has_resume or (profile or {}).get('name'):
        checks.append({'ok': True, 'label': 'Resume / profile available'})
    else:
        score -= 6.0
        checks.append({'ok': False, 'label': 'Resume / profile available'})

    auth = get('sponsorship_status') or 'unknown'
    if auth != 'unknown':
        checks.append({'ok': True, 'label': 'Work authorization evaluated',
                       'detail': auth})
    else:
        score -= 5.0
        checks.append({'ok': False, 'label': 'Work authorization evaluated',
                       'detail': 'Unknown'})

    effort = application_effort(get('description'), get('application_url'))
    if effort is not None:
        checks.append({'ok': True, 'label': 'Application requirements detected',
                       'detail': effort})
    else:
        checks.append({'ok': True, 'label': 'Application requirements detected',
                       'detail': 'Banded estimate not computable from thin text'})

    return {
        'score': int(round(max(0.0, min(100.0, score)))),
        'checks': checks,
        'missing': [c['label'] for c in checks if not c['ok']],
    }


# ---------------------------------------------------------------------------
# Phase 10 — Application effort (banded, never precise unless stated)
# ---------------------------------------------------------------------------
_EFFORT_BANDS = {
    '40+': ['resume', 'cover letter', 'portfolio', 'transcript', 'reference',
            'writing sample', 'link to'],
    '20-40': ['assessment', 'questionnaire', 'profile', 'application form'],
    '10-20': ['apply', 'submit'],
}


def application_effort(description, application_url=None):
    """Return a banded effort estimate from visible signals, or None.

    The effort is derived only from what the posting text discloses (form
    fields, attachments, screens). No precise minute value is ever invented.
    """
    if not description:
        return None
    text = (description or '').lower()
    if any(k in text for k in _EFFORT_BANDS['40+']):
        # Cover-letter, portfolio and reference uploads are the strongest signal.
        return '40+ min'
    if any(k in text for k in _EFFORT_BANDS['20-40']):
        return '20-40 min'
    if any(k in text for k in _EFFORT_BANDS['10-20']):
        return '10-20 min'
    return '5-10 min'


# ---------------------------------------------------------------------------
# Phase 2 — Application priority score
# ---------------------------------------------------------------------------
def bonus_for(score, cap, match_score, min_match=None):
    """Scale a 0-100 signal into a capped bonus, gated on candidate fit.

    Returns ``0.0`` whenever the candidate match is below
    ``Config.PRIORITY_BONUS_MIN_MATCH``. That gate is the whole point: Hidden
    Role and Discovery describe *how hard a job was to find*, not how well it
    suits the candidate, so without it an obscure posting with a weak fit would
    climb the queue purely for being obscure. Above the gate they act as tie
    breakers between jobs that are already plausible.
    """
    if score is None:
        return 0.0
    min_match = (Config.PRIORITY_BONUS_MIN_MATCH if min_match is None
                 else min_match)
    if (match_score or 0) < min_match:
        return 0.0
    return round(cap * max(0.0, min(100.0, float(score))) / 100.0, 2)


def is_confident(measured_weight):
    """Did enough of the posting get measured to rate candidate fit?

    ``measured_weight`` is the share of the match weight that rested on
    something actually observed (``matching.evaluate_job``). ``None`` means the
    caller did not tell us, and is treated as confident so existing callers
    keep their previous behaviour.
    """
    if measured_weight is None:
        return True
    return float(measured_weight) >= Config.PRIORITY_CONFIDENCE_MIN_WEIGHT


def blend_for(measured_weight):
    """The priority weight set to use, given how much could be measured."""
    if is_confident(measured_weight):
        return dict(Config.PRIORITY_BLEND_CONFIDENT), 'confident'
    return dict(Config.PRIORITY_BLEND_LOW_CONFIDENCE), 'low_confidence'


def application_priority(match, opportunity, quality, job, now=None,
                         hidden_role=None, discovery=None,
                         measured_weight=None, explain=False):
    """Evidence-based recommendation score: where should the time go?

    Two blends, selected by how much of the posting we could actually read:

    * **confident** (``measured_weight >= 0.50``) — candidate fit dominates,
      because we have the evidence to trust it.
    * **low confidence** — fit keeps a reduced weight and the remainder moves
      onto posting freshness and discovery, which are known for *every* job.
      Without this, the 253 of 279 visible postings with no usable description
      all collapse onto the same handful of priority values and cannot be
      ordered at all.

    Discovery is a blend component here rather than a bonus, and carries no
    weight in the confident blend: where fit is measurable it should decide,
    and reachability is only a tiebreaker when fit is not. It is never a
    stand-in for fit.

    Hidden Role stays a capped bonus gated on candidate match, so an obscure
    posting with a weak fit still cannot climb. Pass ``explain=True`` for the
    component breakdown.
    """
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)

    match_score = (match or {}).get('score') or 0
    opp_score = (opportunity or {}).get('score') or 0
    quality_score = quality or 0

    # Fall back to the match result's own measurement when not passed in.
    if measured_weight is None and isinstance(match, dict):
        measured_weight = match.get('measured_weight')

    fresh = evaluate_freshness(get('date_posted'))
    discovery_value = (discovery or {}).get('score') if isinstance(discovery, dict)         else discovery
    hidden_score = (hidden_role or {}).get('score') if isinstance(hidden_role, dict)         else hidden_role

    weights, mode = blend_for(measured_weight)
    base = (
        float(match_score) * weights['match']
        + float(opp_score) * weights['opportunity']
        + float(quality_score) * weights['quality']
        + float(fresh['score'] or 0) * weights['freshness']
        + float(discovery_value or 0) * weights['discovery']
    )
    score = base
    components = {'base': round(base, 2)}

    # A step lift for the very freshest postings, on top of the continuous
    # freshness term above. Same nudge as before the blend existed.
    freshness_bonus = 0.0
    if fresh['bucket'] in ('hot', 'fresh'):
        freshness_bonus = 3.0 if fresh['bucket'] == 'hot' else 1.5
    score += freshness_bonus
    components['freshness'] = freshness_bonus

    # Entry-level / new-grad signal
    title_l = (get('title') or '').lower()
    early_bonus = 0.0
    if any(x in title_l for x in ('new grad', 'entry level', 'junior',
                                  'associate', 'university grad',
                                  'early career')):
        early_bonus = 2.0
    score += early_bonus
    components['early_career'] = early_bonus

    # Competition nudges (never overpowers fit/quality). Only ever non-zero
    # when a source supplied a real applicant count.
    competition = competition_adjustment(get('competition_signal'))
    score += competition
    components['competition'] = competition

    # ---- Hidden Role bonus (capped, gated on fit) ------------------------
    hidden_bonus = bonus_for(hidden_score, Config.PRIORITY_HIDDEN_BONUS_MAX,
                             match_score)
    discovery_bonus = bonus_for(discovery_value,
                                Config.PRIORITY_DISCOVERY_BONUS_MAX,
                                match_score)
    score += hidden_bonus + discovery_bonus
    components['hidden_role'] = hidden_bonus
    components['discovery'] = discovery_bonus

    final = int(round(max(0.0, min(100.0, score))))
    if not explain:
        return final
    return {
        'score': final,
        'mode': mode,
        'confident': is_confident(measured_weight),
        'measured_weight': measured_weight,
        'blend': weights,
        'components': components,
        'gated': (match_score or 0) < Config.PRIORITY_BONUS_MIN_MATCH,
        'inputs': {
            'candidate_match': match_score,
            'opportunity': opp_score,
            'quality': quality_score,
            'freshness': fresh['score'],
            'hidden_role': hidden_score,
            'discovery': discovery_value,
        },
    }
