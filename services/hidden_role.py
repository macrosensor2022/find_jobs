"""Hidden Role Score (V2 §5, §15).

Answers one question: *how strongly is this a role I would have missed by
searching obvious job titles, but whose responsibilities actually fit me?*

Before this module, "hidden" was a single boolean (``Job.hidden_fit``) with a
sentence attached. §15 asks for a score built from four named components:

    title mismatch  ·  responsibility overlap  ·  transferable skills  ·
    career pathway

Design rules
------------
* **It is a separate score, not part of candidate match.** ``services/matching``
  owns fit; this owns "would I have found it". Neither reads the other's output
  as an input to its own total.
* **It never inflates a poor match.** This module has no path to
  ``final_score``. ``services/priority`` applies it as a small, capped bonus
  that is gated behind a minimum candidate-match floor, so a weak fit cannot be
  rescued by being obscure. See ``Config.PRIORITY_BONUS_MIN_MATCH``.
* **An obvious title scores 0.** If a normal search for the role's own family
  would already have surfaced it, it is not a hidden role — regardless of how
  well it fits. This is what keeps the score meaningful rather than a second
  fit score.
* **Fully deterministic.** Keyword/phrase evidence and counts only. No model,
  no randomness, no invented signal.
* **Explainable.** Every result carries per-component sub-scores and the
  concrete evidence behind them.
"""

from config import careers
from config.settings import Config

#: Component weights. Title mismatch leads because it is the definition of
#: "hidden"; responsibility overlap is the evidence that it is nonetheless a
#: fit. Transferable skills and pathway refine, they do not dominate.
DEFAULT_WEIGHTS = {
    'title_mismatch': 0.35,
    'responsibility_overlap': 0.30,
    'transferable_skills': 0.20,
    'career_pathway': 0.15,
}

#: Substantive signal count -> overlap sub-score. Deliberately steep at the
#: bottom: one keyword is noise, two is a pattern, four is a real overlap.
_OVERLAP_BANDS = ((0, 0.0), (1, 25.0), (2, 55.0), (3, 80.0), (4, 100.0))


def _weights(overrides=None):
    weights = dict(getattr(Config, 'HIDDEN_ROLE_WEIGHTS', DEFAULT_WEIGHTS))
    if overrides:
        for key, value in overrides.items():
            if key in weights and value is not None:
                weights[key] = float(value)
    total = sum(weights.values())
    return {k: v / total for k, v in weights.items()} if total else weights


def _overlap_score(count):
    score = 0.0
    for threshold, value in _OVERLAP_BANDS:
        if count >= threshold:
            score = value
    return score


def title_mismatch_score(family_result):
    """How far the title is from what an ordinary search would have found.

    100  the title names no career family at all ("Technology Analyst") — a
         title-based search would never return it
     85  the title is a family title we recognise, but not one an ordinary
         seeker would type ("Business Systems Analyst", "Operations Analyst").
         This is the §5 flagship case.
     60  the title is an obvious one, but the work is *dominantly* another
         family ("Software Engineer" whose description is mostly AI work)
      0  the title is obvious and honestly describes the work

    "Obvious" comes from ``role_family.title_is_obvious`` — one authority for
    the whole engine. An earlier version decided this locally from the
    classifier's ``method``, which treated every title in the taxonomy as
    obvious and scored "Business Systems Analyst" at 0.
    """
    if not family_result:
        return 0.0, None
    method = family_result.get('method')
    family = family_result.get('family')

    if method in ('qa_excluded', 'unclassified'):
        return 0.0, 'Not classified into a target family'
    if method == 'description':
        return 100.0, 'Title names no career family; classified from the work itself'
    if method != 'title':
        return 0.0, None

    if not family_result.get('title_is_obvious'):
        return 85.0, (
            f'"{careers.label_for(family)}" work under a title an ordinary '
            'search would not think to use'
        )

    # The title is one people search for. It is only a mismatch if the work is
    # dominantly a *different* family — a secondary family with strictly more
    # signal evidence than the title's own family. Requiring strictly more
    # matters: a rich description almost always touches a second family, so a
    # mere tie is not evidence the title is wrong.
    secondary = family_result.get('secondary')
    counts = family_result.get('signal_counts') or {}
    if secondary and secondary != family:
        if counts.get(secondary, 0) > counts.get(family, 0):
            return 60.0, (
                f'Title reads as {careers.label_for(family)}, but the work is '
                f'mostly {careers.label_for(secondary)}'
            )
    return 0.0, 'Title already names the role family — an ordinary search finds it'


def responsibility_overlap_score(family_result):
    """How much of the posting's actual work overlaps the target families.

    Counts the *substantive* signals the family classifier matched — generic
    office vocabulary is excluded upstream (``careers.WEAK_SIGNALS``), because
    "some reporting in excel" is not evidence of a data role.
    """
    if not family_result:
        return 0.0, [], None
    signals = [
        s for s in (family_result.get('hidden_signals') or [])
        if not careers.is_weak_signal(s)
    ]
    score = _overlap_score(len(signals))
    detail = (
        f'{len(signals)} substantive responsibility signals: '
        + ', '.join(signals[:6])
    ) if signals else 'No substantive responsibility overlap found'
    return score, signals, detail


def transferable_skills_score(skills_matrix):
    """Share of the skills the posting asks for that the profile can cover.

    ``MATCHED`` counts fully and ``PARTIAL`` counts half — a partial is a
    bridgeable adjacency (profile has SQL, posting wants T-SQL), which is
    exactly what makes a non-obvious role reachable.

    Returns ``None`` when the description was too thin to build a matrix, so
    the caller can drop the component instead of scoring it as zero. Scoring a
    thin posting as "no transferable skills" would be inventing a negative.
    """
    if not skills_matrix or skills_matrix.get('note'):
        return None, 'Description too thin to assess transferable skills'
    matched = len(skills_matrix.get('matched') or [])
    partial = len(skills_matrix.get('partial') or [])
    missing = len(skills_matrix.get('missing') or [])
    total = matched + partial + missing
    if not total:
        return None, 'The posting listed no recognizable skills'
    covered = matched + 0.5 * partial
    score = 100.0 * covered / total
    return score, (
        f'{matched} matched and {partial} bridgeable of {total} skills asked for'
    )


def career_pathway_score(family_result):
    """Does this lead somewhere on the candidate's target path? (§14)

    Uses the family's configured ``fit_priority`` — the lanes with documented
    production evidence rank above the lanes with lighter evidence. A posting
    outside the seven families scores 0: an obscure role that leads nowhere
    relevant is not an opportunity.
    """
    if not family_result:
        return 0.0, None
    family = family_result.get('family')
    if not family or family == 'OTHER':
        return 0.0, 'Role does not map onto a target career pathway'
    priority = careers.fit_priority(family)
    score = 100.0 if priority == 1 else 80.0
    return score, (
        f'Leads toward {careers.label_for(family)} '
        f'(priority {priority} pathway for your background)'
    )


def evaluate_hidden_role(family_result=None, skills_matrix=None, weights=None):
    """Score how strongly this is a hidden opportunity. Returns a dict.

    Keys: ``score`` (0-100 int), ``is_hidden`` (bool), ``breakdown``,
    ``weights``, ``reasons``, ``signals``, ``summary``.

    The score is 0 for any posting whose title already names its family — see
    the module docstring. That is a definition, not a penalty.
    """
    weights = _weights(weights)
    family_result = family_result or {}

    title_score, title_detail = title_mismatch_score(family_result)
    overlap_score, signals, overlap_detail = responsibility_overlap_score(family_result)
    skills_score, skills_detail = transferable_skills_score(skills_matrix)
    pathway_score, pathway_detail = career_pathway_score(family_result)

    components = {
        'title_mismatch': title_score,
        'responsibility_overlap': overlap_score,
        'career_pathway': pathway_score,
    }
    # Transferable skills is dropped (not zeroed) when it is unknowable, and
    # its weight is redistributed across the components we could measure.
    if skills_score is not None:
        components['transferable_skills'] = skills_score

    live_weight = sum(weights[k] for k in components) or 1.0
    total = sum(components[k] * weights[k] for k in components) / live_weight

    # A title that already names its own family is by definition not hidden.
    # Zeroing here rather than letting the other components carry it is what
    # stops this becoming a second candidate-fit score.
    if title_score <= 0.0:
        total = 0.0

    score = int(round(max(0.0, min(100.0, total))))
    is_hidden = bool(family_result.get('hidden_fit')) and score > 0

    reasons = [d for d in (title_detail, overlap_detail, skills_detail,
                           pathway_detail) if d]

    # §5 — a score must always carry its explanation. `hidden_fit_reason` is
    # only set when the *title* is non-obvious, but a score can also come from
    # the cross-family case (an obvious title whose work is mostly another
    # family). 127 of 142 scored hidden roles had no reason at all, so the
    # card showed "Hidden role 83" with nothing behind it.
    summary = None
    if score > 0:
        summary = family_result.get('hidden_fit_reason') or title_detail or (
            'Responsibilities overlap your background even though the title '
            'does not advertise the role family.'
        )

    breakdown = {k: round(v, 1) for k, v in components.items()}
    if skills_score is None:
        breakdown['transferable_skills'] = None

    return {
        'score': score,
        'is_hidden': is_hidden,
        'breakdown': breakdown,
        'weights': {k: round(v, 3) for k, v in weights.items()},
        'measured_weight': round(live_weight, 3),
        'signals': signals,
        'reasons': reasons,
        'summary': summary,
        'note': 'A title that already names its own family scores 0 — an '
                'ordinary search would have found it.',
    }
