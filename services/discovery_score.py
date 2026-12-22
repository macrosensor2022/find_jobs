"""Discovery Score (V2 §15).

Answers: *how likely is it that a normal job search would have missed this
posting?*

This is a **reachability** score, not a fit score. §15 is explicit that it must
be estimated from measurable signals and must not invent applicant counts or
competition levels.

Design rules
------------
* **No candidate-fit input, at all.** This module never reads the candidate
  match score, skills, education, experience, responsibilities or the profile.
  A perfect-fit job posted on LinkedIn scores *low*; a mediocre-fit job buried
  on a manufacturer's Greenhouse board in Green Bay scores *high*. If fit
  leaked in, the score would just be a second ranking of the same thing and
  would double-count fit wherever both are used. ``evaluate_discovery`` takes
  only the five inputs below and physically cannot see fit.
* **Nothing invented.** Applicant counts, competition levels, salary and
  sponsorship are never consulted or inferred. Every component is a fact we
  already stored: the source name, how many sources saw it, the title text,
  the classified industry, the location text.
* **Unknowns score neutral, not favourable.** A missing industry or
  unparseable location scores 50, never 100 — obscurity we cannot verify is
  not evidence of obscurity.
* **Fully deterministic and explainable**: fixed tables and counts, with a
  per-component breakdown.

The five components, most to least weighted:

    source_directness   only on the employer's own ATS vs. on an aggregator
    title_obviousness   would a standard title search have returned it
    source_breadth      how many independent sources saw the same posting
    industry_obscurity  outside the default high-volume tech sectors
    market_obscurity    outside the six metros everyone searches
"""

from config import careers, locations
from config.settings import Config
from services import role_family
from services.text_utils import word_present

DEFAULT_WEIGHTS = {
    'source_directness': 0.30,
    'title_obviousness': 0.25,
    'source_breadth': 0.20,
    'industry_obscurity': 0.15,
    'market_obscurity': 0.10,
}

#: How hard a source is to stumble across.
#:
#: An employer's own ATS board is the hardest: you have to already know the
#: company exists and think to check. LinkedIn and Indeed are the easiest —
#: everyone searching the role sees those, so a posting found there carries no
#: discovery value at all.
SOURCE_DIRECTNESS = {
    # Employer-direct ATS boards
    'greenhouse': 100.0,
    'lever': 100.0,
    'ashby': 100.0,
    'smartrecruiters': 100.0,
    'workday': 100.0,
    'ats': 95.0,
    'company': 100.0,
    # Curated community feeds — public, but not a default search surface
    'github_newgrad': 55.0,
    'github_intern': 55.0,
    'nuworks': 60.0,
    # Niche/regional aggregators
    'arbeitnow': 35.0,
    'remotive': 30.0,
    'remoteok': 30.0,
    'themuse': 30.0,
    'adzuna': 25.0,
    # A public, searchable job index: an aggregator, however employer-direct
    # the link it relays.
    'freehire': 25.0,
    'jsearch': 25.0,
    # Everyone already searches these
    'linkedin': 5.0,
    'indeed': 5.0,
}
_UNKNOWN_SOURCE = 50.0

#: Independent sources that saw the posting -> obscurity. A posting seen by
#: four aggregators is being broadcast; one seen only once is not.
_BREADTH_BANDS = ((1, 100.0), (2, 70.0), (3, 45.0), (4, 20.0))
_BREADTH_FLOOR = 10.0

_NEUTRAL = 50.0


def _weights(overrides=None):
    weights = dict(getattr(Config, 'DISCOVERY_WEIGHTS', DEFAULT_WEIGHTS))
    if overrides:
        for key, value in overrides.items():
            if key in weights and value is not None:
                weights[key] = float(value)
    total = sum(weights.values())
    return {k: v / total for k, v in weights.items()} if total else weights


def source_directness_score(source):
    """How employer-direct the source is."""
    if not source:
        return _UNKNOWN_SOURCE, 'Source not recorded'
    key = str(source).strip().lower()
    if key in SOURCE_DIRECTNESS:
        score = SOURCE_DIRECTNESS[key]
        if score >= 95:
            detail = f'Found on the employer\'s own ATS ({key})'
        elif score >= 50:
            detail = f'Found on a curated feed ({key})'
        elif score >= 25:
            detail = f'Found on an aggregator ({key})'
        else:
            detail = f'Found on a mainstream job board ({key}) — widely seen'
        return score, detail
    return _UNKNOWN_SOURCE, f'Unrecognized source ({key})'


def title_obviousness_score(title):
    """Would a *normal* job search have returned this title?

    §15 frames the question from an ordinary seeker's point of view, so this
    uses ``role_family.title_is_obvious`` — the same authority the Hidden Role
    Score uses — rather than our own configured query variants. The two are
    not the same thing: we deliberately search "Business Systems Analyst",
    but an ordinary seeker looking for data work would not type it, so the
    posting still carries real discovery value.

    Returns the *obscurity* score:
        0  an obvious title ("Data Engineer", "Software Engineer")
       70  a family title an ordinary seeker would not use
      100  matches nothing in the taxonomy
    """
    title_l = (title or '').strip().lower()
    if not title_l:
        return _NEUTRAL, 'No title recorded'

    if role_family.title_is_obvious(title_l):
        return 0.0, 'An obvious title that any search for the role would return'

    for phrase, family in careers.all_titles():
        if word_present(phrase, title_l):
            return 70.0, (
                f'"{phrase}" is a {careers.label_for(family)} title an '
                'ordinary search would not think to use'
            )

    return 100.0, 'Title matches none of the standard searches'


def source_breadth_score(source_count):
    """Fewer independent sources -> less discoverable."""
    try:
        count = int(source_count) if source_count is not None else 1
    except (TypeError, ValueError):
        count = 1
    count = max(1, count)
    score = _BREADTH_FLOOR
    for threshold, value in _BREADTH_BANDS:
        if count <= threshold:
            score = value
            break
    else:
        score = _BREADTH_FLOOR
    if count == 1:
        detail = 'Seen on only one source'
    else:
        detail = f'Seen on {count} independent sources — more widely listed'
    return score, detail


def industry_obscurity_score(industry, under_the_radar=None):
    """Outside the default high-volume tech sectors (§6).

    "Under the radar" is a statement about search habits, never about
    competition — §6 forbids the latter without evidence.
    """
    if under_the_radar is True:
        return 100.0, 'Industry sits outside the default high-volume tech sectors'
    if not industry or str(industry).upper() == 'UNKNOWN':
        return _NEUTRAL, 'Industry could not be determined from the posting'
    key = str(industry).upper()
    if key in (getattr(Config, 'UNDER_THE_RADAR_INDUSTRIES', None) or []):
        return 100.0, 'Industry sits outside the default high-volume tech sectors'
    if key in (getattr(Config, 'CORE_INDUSTRIES', None) or []):
        return 25.0, 'Industry is one of the high-volume sectors already searched'
    return _NEUTRAL, 'Industry not classified against the taxonomy'


def _location_tokens(location, worksite_state=None):
    text = (location or '').lower()
    return text, (worksite_state or '').strip().upper()


def market_obscurity_score(location, worksite_state=None, is_remote=None):
    """Outside the six metros every tech job seeker searches (§7)."""
    text, state = _location_tokens(location, worksite_state)

    if not text and not state:
        if is_remote:
            return 30.0, 'Remote role — widely visible'
        return _NEUTRAL, 'Location not stated in the posting'

    for metro in locations.cities_for('MAJOR_METROS'):
        if metro.lower() in text:
            return 15.0, f'{metro} is one of the metros everyone searches'

    if 'remote' in text or is_remote:
        return 30.0, 'Remote role — widely visible'

    for group in locations.LOCATION_GROUPS:
        if group in ('MAJOR_METROS', 'NATIONWIDE'):
            continue
        for city in locations.cities_for(group):
            if city.lower() in text:
                return 100.0, (
                    f'{city} is a smaller market outside the usual search set'
                )
        code = locations.state_for(group)
        if code and state and code == state:
            return 85.0, f'{code} is outside the usual metro search set'

    return _NEUTRAL, 'Location not matched against the configured markets'


def evaluate_discovery(source=None, title=None, source_count=None,
                       industry=None, under_the_radar=None, location=None,
                       worksite_state=None, is_remote=None, weights=None):
    """Estimate how likely a normal search would have missed this posting.

    Takes only reachability inputs. There is deliberately no parameter for the
    candidate match score, skills or profile — see the module docstring.
    """
    weights = _weights(weights)

    directness, directness_detail = source_directness_score(source)
    obviousness, obviousness_detail = title_obviousness_score(title)
    breadth, breadth_detail = source_breadth_score(source_count)
    industry_score, industry_detail = industry_obscurity_score(
        industry, under_the_radar)
    market, market_detail = market_obscurity_score(
        location, worksite_state, is_remote)

    components = {
        'source_directness': directness,
        'title_obviousness': obviousness,
        'source_breadth': breadth,
        'industry_obscurity': industry_score,
        'market_obscurity': market,
    }
    total = sum(components[k] * weights[k] for k in components)
    score = int(round(max(0.0, min(100.0, total))))

    return {
        'score': score,
        'breakdown': {k: round(v, 1) for k, v in components.items()},
        'weights': {k: round(v, 3) for k, v in weights.items()},
        'reasons': [directness_detail, obviousness_detail, breadth_detail,
                    industry_detail, market_detail],
        'note': 'Estimates how hard this posting is to find, from source, '
                'title, industry and market only. It is not a measure of fit, '
                'and it never uses applicant or competition data.',
    }


def evaluate_discovery_for(job, weights=None):
    """``evaluate_discovery`` for a stored Job row or job dict."""
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    return evaluate_discovery(
        source=get('source'),
        title=get('title'),
        source_count=get('source_count'),
        industry=get('industry'),
        under_the_radar=get('under_the_radar'),
        location=get('location'),
        worksite_state=get('worksite_state'),
        is_remote=get('is_remote'),
        weights=weights,
    )
