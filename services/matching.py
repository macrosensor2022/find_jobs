"""The explainable candidate match engine.

Produces a 0-100 score composed of seven weighted dimensions, plus the
reasons, gaps and risks behind it. Nothing here returns a bare number.
"""

from config.settings import Config
from services.experience import analyze_experience
from services.location_pref import score_location
from services.requirements import score_education, score_responsibilities
from services.role_classifier import classify_role
from services.role_family import classify_family
from services.skill_gaps import skill_gap_matrix
from services.skills import score_skills
from services.sponsorship import assess_sponsorship
from services.text_utils import clean_html

DIMENSIONS = ('skills', 'responsibilities', 'experience', 'education',
              'role', 'location', 'authorization')

# These dimensions can only be judged from the posting text. When there is no
# usable description they are scored as genuinely unknown (neutral 50) instead
# of taking their optimistic "nothing disqualifying found" default — otherwise a
# job with no description outranks one we can actually verify.
_TEXT_DEPENDENT = ('skills', 'responsibilities', 'experience', 'education',
                   'authorization')
#: Judgeable from the title and location string alone — no description needed.
_ALWAYS_MEASURABLE = ('role', 'location')
_NEUTRAL = 50.0


def default_weights(overrides=None):
    weights = dict(Config.MATCH_WEIGHTS)
    if overrides:
        for key, value in overrides.items():
            if key in weights and value is not None:
                weights[key] = float(value)
    total = sum(weights.values())
    if total <= 0:
        return dict(Config.MATCH_WEIGHTS)
    return {k: v / total for k, v in weights.items()}


def evaluate_job(job, profile_skills=None, weights=None, location_prefs=None):
    """Score one job against the candidate profile.

    `job` is a plain dict (or model-like object) with title/company/location/
    description and optional worksite_state, is_remote, sponsorship_hint.
    """
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)

    title = get('title') or ''
    description = get('description') or ''
    company = get('company') or ''
    location = get('location') or ''
    clean_desc = clean_html(description)
    # Company name is deliberately excluded from skill matching: a company
    # called "Spark Analytics" must not inflate the technical score.
    job_text = f'{title}\n{clean_desc}'.lower()

    weights = default_weights(weights)
    skills_profile = profile_skills or Config.PROFILE_SKILLS

    role = classify_role(title, clean_desc)
    family = classify_family(title, clean_desc)
    exp = analyze_experience(title, clean_desc)
    skills_matrix = skill_gap_matrix({
        'title': title,
        'description': clean_desc,
        'profile_skills': skills_profile,
    })
    skills = score_skills(job_text, skills_profile)
    resp = score_responsibilities(job_text)
    edu = score_education(clean_desc)
    loc = score_location(location, clean_desc,
                         state=get('worksite_state'),
                         is_remote=get('is_remote'),
                         preferences=location_prefs)
    auth = assess_sponsorship(title, clean_desc,
                              feed_hint=get('sponsorship_hint'),
                              source=get('source'))

    dimension_scores = {
        'skills': skills['score'],
        'responsibilities': resp['score'],
        'experience': exp['score'],
        'education': edu['score'],
        'role': role['score'],
        'location': loc['score'],
        'authorization': auth['score'],
    }

    has_text = len(clean_desc.strip()) >= Config.MIN_DESCRIPTION_CHARS
    if not has_text:
        for dimension in _TEXT_DEPENDENT:
            # Only pull optimistic scores down; a genuine red flag found in the
            # title (e.g. "Senior") must keep its penalty.
            dimension_scores[dimension] = min(dimension_scores[dimension], _NEUTRAL)

    # ---- Which dimensions did we actually get to measure? ----------------
    # `role` and `location` are judgeable from the title and location string
    # alone. The text-dependent five need a real description. `authorization`
    # needs sponsorship evidence — it resolved to a flat 50 for every stored
    # job because the E-Verify/LCA evidence files are not loaded, so 5% of the
    # weight was contributing no ranking information at all.
    measured = set(_ALWAYS_MEASURABLE)
    if has_text:
        measured |= set(_TEXT_DEPENDENT)
        measured.discard('authorization')
    if auth['status'] != 'unknown':
        measured.add('authorization')

    # Dead weight is redistributed over the dimensions that still carry a
    # signal rather than averaged in as a neutral 50. With `authorization`
    # unknown this barely moves the number (50 *is* the neutral) — the point
    # is that a dimension we could not assess stops diluting the rest.
    #
    # The text-dependent five stay in the average even when clamped: their
    # clamped 50 is a deliberate "unknown, assume neutral" statement about a
    # posting we could not read, and dropping them would let a title-only
    # match score 100. Only `authorization` is dropped, because it is
    # unknowable rather than merely unread.
    scoring_weights = {
        d: weights[d] for d in DIMENSIONS
        if d != 'authorization' or 'authorization' in measured
    }
    scoring_total = sum(scoring_weights.values()) or 1.0
    total = sum(dimension_scores[d] * scoring_weights[d]
                for d in scoring_weights) / scoring_total
    score = int(round(max(0.0, min(100.0, total))))

    # Share of the match weight that rests on something we actually observed.
    # `services/priority` uses this to decide how much of the ranking to put
    # on candidate fit versus on signals known for every job.
    measured_weight = round(sum(weights[d] for d in measured), 4)

    reasons, gaps, risks = _explain(skills, resp, exp, edu, role, loc, auth)
    if not has_text:
        risks.insert(0, 'Provisional score: the posting text was not available, '
                        'so requirements could not be checked')

    # Hidden fit surfaces as a reason to apply when the title looked off-target.
    if family.get('hidden_fit'):
        reasons.append('💎 ' + family['hidden_fit_reason'])
    # Skill-gap matrix reinforces gaps (must-have gaps cost more than nice-to-have).
    must_have_gaps = skills_matrix.get('must_have_gaps') or []
    for gap in must_have_gaps[:3]:
        if gap not in gaps:
            gaps.append(f'{gap} (must-have)')

    eligible = not exp['hard_drop'] and not role['avoid'] and auth['status'] != 'red'
    disqualifiers = []
    if exp['hard_drop']:
        disqualifiers.extend(exp['reasons'])
    if role['avoid']:
        disqualifiers.extend(role['reasons'])
    if auth['status'] == 'red':
        disqualifiers.append(auth['reason'])

    return {
        'score': score,
        'eligible': eligible,
        'disqualifiers': disqualifiers,
        'weights': weights,
        'breakdown': {d: round(dimension_scores[d], 1) for d in DIMENSIONS},
        'measured': sorted(measured),
        'measured_weight': measured_weight,
        'has_description': has_text,
        'contributions': {
            d: round(dimension_scores[d] * weights[d], 2) for d in DIMENSIONS
        },
        'reasons': reasons,
        'gaps': gaps,
        'risks': risks,
        'role': role,
        'role_family': family,
        'experience': exp,
        'skills': skills,
        'skills_matrix': skills_matrix,
        'responsibilities': resp,
        'education': edu,
        'location': loc,
        'authorization': auth,
        'company': company,
        'confidence': _confidence(skills, resp, clean_desc),
    }


def _explain(skills, resp, exp, edu, role, loc, auth):
    reasons, gaps, risks = [], [], []

    for skill in skills['matched'][:8]:
        reasons.append(skill)
    for skill in skills['missing'][:6]:
        gaps.append(skill)
    if skills['note']:
        risks.append(skills['note'])

    for bucket in resp['covered'][:4]:
        reasons.append(bucket.replace('_', ' ').title())
    for bucket in resp['uncovered'][:3]:
        gaps.append(bucket.replace('_', ' ').title() + ' experience is limited')
    if resp['note']:
        risks.append(resp['note'])

    reasons.extend(exp['reasons'] if not exp['hard_drop'] else [])
    risks.extend(exp['risks'])
    if exp['hard_drop']:
        risks.extend(exp['reasons'])
    if exp['required_years'] is not None and exp['required_years'] >= 2:
        gaps.append(f"{exp['required_years']:g} years experience required")

    reasons.extend(edu['reasons'])
    risks.extend(edu['risks'])
    reasons.extend(role['reasons'] if role['tier'] else [])
    if not role['tier'] and not role['avoid']:
        risks.extend(role['reasons'])
    if role['avoid']:
        risks.extend(role['reasons'])
    reasons.extend(loc['reasons'])
    risks.extend(loc['risks'])

    if auth['status'] == 'green':
        reasons.append(auth['reason'])
    elif auth['status'] == 'red':
        risks.append(auth['reason'])
    elif auth['status'] == 'yellow':
        risks.append(auth['reason'])

    dedupe = lambda seq: list(dict.fromkeys(x for x in seq if x))
    return dedupe(reasons), dedupe(gaps), dedupe(risks)


def _confidence(skills, resp, description):
    """How much the score can be trusted, given description completeness."""
    if len(description) < 200:
        return 'low'
    if skills['confidence'] == 'high' and resp['confidence'] in ('high', 'medium'):
        return 'high'
    if skills['confidence'] == 'low' and resp['confidence'] == 'low':
        return 'low'
    return 'medium'
