"""Final ranking: combines candidate match, opportunity and quality."""

from datetime import datetime, timezone

from config.settings import Config
from services.discovery_score import evaluate_discovery
from services.golden import golden_opportunity_score
from services.hidden_role import evaluate_hidden_role
from services.matching import evaluate_job
from services.opportunity import evaluate_opportunity
from services.priority import (application_effort, application_priority,
                               application_readiness, recommendation_for)
from services.quality import evaluate_quality


def final_score(match_score, opportunity_score, quality_score,
                match_weight=None, opportunity_weight=None):
    """FINAL = w1*match + w2*opportunity, scaled down by poor quality.

    Quality is a multiplier rather than an addend so that an untrustworthy
    listing can never outrank a verified one on keyword score alone.
    """
    match_weight = (
        Config.CANDIDATE_MATCH_WEIGHT if match_weight is None else match_weight
    )
    opportunity_weight = (
        Config.OPPORTUNITY_WEIGHT if opportunity_weight is None else opportunity_weight
    )
    total_weight = match_weight + opportunity_weight
    if total_weight <= 0:
        match_weight, opportunity_weight, total_weight = 0.7, 0.3, 1.0

    blended = (
        (match_score or 0) * match_weight + (opportunity_score or 0) * opportunity_weight
    ) / total_weight

    # 100 quality -> x1.0, 40 quality -> x0.82, 0 quality -> x0.70
    multiplier = 0.70 + 0.30 * (max(0, min(100, quality_score or 0)) / 100.0)
    return round(max(0.0, min(100.0, blended * multiplier)), 2)


def score_job(job, profile_skills=None, watchlist=None, weights=None,
              location_prefs=None, opportunity_weights=None, now=None):
    """Run the full scoring pipeline for one job and return a flat result."""
    _get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    match = evaluate_job(job, profile_skills=profile_skills, weights=weights,
                         location_prefs=location_prefs)
    opportunity = evaluate_opportunity(job, match_result=match, watchlist=watchlist,
                                       weights=opportunity_weights)
    quality = evaluate_quality(job)

    # V2 §15 — three scores that stay separate from candidate match.
    #
    # `final_score` deliberately blends ONLY candidate match and opportunity
    # (moderated by quality). Hidden Role and Discovery are not in it: one
    # measures how easy the job was to overlook and the other how hard it was
    # to find, and neither is evidence that the candidate suits the role.
    # They reach the ranking through `application_priority`, capped and gated
    # on candidate fit.
    hidden_role = evaluate_hidden_role(
        family_result=match.get('role_family'),
        skills_matrix=match.get('skills_matrix'),
    )
    discovery = evaluate_discovery(
        source=_get('source'),
        title=_get('title'),
        source_count=_get('source_count'),
        industry=_get('industry'),
        under_the_radar=_get('under_the_radar'),
        location=_get('location'),
        worksite_state=_get('worksite_state'),
        is_remote=_get('is_remote'),
    )

    final = final_score(match['score'], opportunity['score'], quality['score'])

    # Phase 2 — application priority + recommendation (a recommendation to
    # spend time, never a claim of likely interview).
    priority_detail = application_priority(
        match, opportunity, quality['score'], job,
        hidden_role=hidden_role, discovery=discovery,
        measured_weight=match.get('measured_weight'), explain=True,
    )
    priority = priority_detail['score']
    # The confidence clamp: a posting we could not read is held at REVIEW in
    # both directions. LOW PRIORITY / SKIP would assert a poor fit and
    # APPLY NOW / HIGH PRIORITY would recommend applying, and we have evidence
    # for neither. The numeric priority score is untouched and still orders
    # the list.
    #
    # The second clamp is work authorization. `us_eligible` is tri-state:
    # False only when the posting itself names a worksite outside the US.
    # "Remote - Spain" used to score 92 on location under the label
    # "Remote (US)" and land in APPLY NOW; the user is on OPT, so that was
    # advice they could not act on.
    #
    # The third is a relayed preview (Freehire): roughly the first thousand
    # characters of the posting, enough to clear the "usable description"
    # bar but not to have read the whole requirements list — a "5+ years"
    # line past the cut-off would go unseen. Until enrichment has read the
    # employer's own posting, the band is held at REVIEW exactly like any
    # other provisional posting. Only the band; the numeric score, the blend
    # and every threshold are untouched.
    from services.enrichment import is_relayed_preview
    preview_only = is_relayed_preview(job)
    us_eligible = (match.get('location') or {}).get('us_eligible')
    recommendation = recommendation_for(
        priority,
        confident=False if preview_only else priority_detail['confident'],
        us_eligible=us_eligible,
    )
    if preview_only and recommendation['action'] != recommendation_for(
            priority, confident=priority_detail['confident'],
            us_eligible=us_eligible)['action']:
        recommendation['reason'] = (
            'Only a preview of this posting has been read so far; the full '
            "text comes from the employer's own site — review before applying"
        )
    # The eligibility gate: hard failures override every band, unknowns hold
    # a positive band at REVIEW. It also decides whether Apply is offered
    # (Job.to_dict), so it is persisted with the priority breakdown.
    from services.eligibility import evaluate as evaluate_eligibility
    from services.posting_facts import extract as extract_facts
    from services.priority import gate_recommendation
    facts = extract_facts(_get('title'), _get('description'), _get('location'),
                          (match.get('location') or {}).get('remote_type'))
    eligibility = evaluate_eligibility(job, match, preview_only=preview_only, facts=facts)
    recommendation = gate_recommendation(recommendation, eligibility)
    priority_detail['eligibility'] = eligibility
    priority_detail['preview_only'] = preview_only
    priority_detail['us_eligible'] = us_eligible
    priority_detail['band_clamped'] = (
        recommendation['action'] != recommendation_for(priority)['action']
    )

    # Phase 9 — application readiness. The caller may pass profile context via
    # the `profile` kwarg; when absent the resume availability check is simply
    # unknown and slightly dents the score.
    _profile = profile_skills.get('_profile') if isinstance(profile_skills, dict) else {}
    readiness = application_readiness(job, profile=_profile or None)

    # Phase 10 — application effort (banded estimate from posting signals).
    effort = application_effort(_get('description'))

    # V3 — Golden opportunity score: a sibling composite derived from the same
    # sub-scores above. It never overrides a poor match.
    auth_status = (match.get('authorization') or {}).get('status') or 'unknown'
    golden_result = golden_opportunity_score(
        match_score=match['score'],
        freshness_score=opportunity.get('freshness', {}).get('score'),
        auth_status=auth_status,
        quality_score=quality['score'],
        effort_estimate=effort,
        industry_opp_score=_get('industry_opportunity_score'),
        contact_relevance_score=_get('contact_relevance_score'),
        competition_signal=_get('competition_signal'),
    )

    return {
        'candidate_match_score': match['score'],
        'opportunity_score': opportunity['score'],
        'job_quality_score': quality['score'],
        'hidden_role_score': hidden_role['score'],
        'discovery_score': discovery['score'],
        'match_confidence': match.get('confidence'),
        'match_measured_weight': match.get('measured_weight'),
        'priority_mode': priority_detail['mode'],
        'final_score': final,
        'golden_opportunity_score': golden_result['score'],
        'application_priority_score': priority,
        'application_recommendation': recommendation['action'],
        'application_readiness_score': readiness['score'],
        'application_effort_estimate': effort,
        'eligible': match['eligible'] and quality['score'] >= Config.MIN_QUALITY_FOR_RANKING,
        'disqualifiers': match['disqualifiers'],
        'match': match,
        'opportunity': opportunity,
        'quality': quality,
        'readiness': readiness,
        'recommendation': recommendation,
        'freshness': opportunity['freshness'],
        'golden': golden_result,
        'hidden_role': hidden_role,
        'discovery': discovery,
        'priority_detail': priority_detail,
        'eligibility': eligibility,
        'posting_facts': facts,
        'scored_at': (now or datetime.now(timezone.utc)),
    }


def apply_to_model(job_model, result):
    """Persist a scoring result onto a Job model instance."""
    import json

    match = result['match']
    job_model.candidate_match_score = result['candidate_match_score']
    job_model.opportunity_score = result['opportunity_score']
    job_model.job_quality_score = result['job_quality_score']
    job_model.final_score = result['final_score']
    job_model.match_score = result['candidate_match_score']
    job_model.match_breakdown = json.dumps(match['breakdown'])
    job_model.match_reasons = json.dumps(match['reasons'][:12])
    job_model.match_gaps = json.dumps(match['gaps'][:10])
    job_model.match_risks = json.dumps(
        (match['risks'] + result['quality']['flags'])[:12]
    )
    job_model.opportunity_breakdown = json.dumps(result['opportunity']['breakdown'])
    job_model.quality_flags = json.dumps(result['quality']['flags'])

    auth = match['authorization']
    job_model.sponsorship_status = auth['status']
    job_model.sponsorship_evidence = auth['evidence']
    job_model.sponsorship_evidence_source = auth['evidence_source']
    job_model.sponsorship_reason = auth['reason']
    job_model.sponsorship_screen = auth['status'] == 'red'

    role = match['role']
    job_model.role_family = role['family']
    job_model.role_tier = role['tier']
    job_model.seniority_level = role['seniority']
    job_model.remote_type = match['location']['remote_type']

    exp = match['experience']
    job_model.required_years = exp['required_years']
    job_model.exp_hard_drop = exp['hard_drop']

    freshness = result['freshness']
    job_model.freshness_bucket = freshness['bucket']
    job_model.freshness_hours = freshness['hours']
    job_model.scored_at = result['scored_at']
    if result.get('posting_facts') is not None:
        job_model.posting_facts = json.dumps(result['posting_facts'])

    # Flags that let the "only realistic applications" filter run in SQL
    # instead of loading and re-scoring every row.
    job_model.location_blocked = match['location']['score'] <= Config.LOCATION_BLOCK_MAX
    job_model.role_blocked = match['role']['score'] < Config.ROLE_BLOCK_MIN

    # ---- Phase 2 / 5 / 8 / 9 / 10 persisted scores ----
    job_model.application_priority_score = result.get('application_priority_score')
    job_model.application_recommendation = result.get('application_recommendation')
    job_model.application_readiness_score = result.get('application_readiness_score')
    job_model.application_effort_estimate = result.get('application_effort_estimate')

    # ---- V3 — Golden opportunity (sibling signal; never overrides match) ----
    job_model.golden_opportunity_score = result.get('golden_opportunity_score')

    readiness = result.get('readiness') or {}
    job_model.readiness_breakdown = json.dumps(readiness)

    # Role family + hidden fit and skill-gap matrix from the match.
    family = (result.get('match') or {}).get('role_family') or {}
    job_model.role_family = family.get('family') or job_model.role_family
    job_model.hidden_fit = bool(family.get('hidden_fit'))
    if job_model.role_family and not job_model.match_reasons:
        job_model.match_reasons = json.dumps(family.get('reasons') or [])

    # ---- V2 §15 — Hidden Role + Discovery, stored as their own scores ----
    # Kept out of final_score on purpose (see score_job). Persisted with their
    # breakdowns so a card can explain the number instead of asserting it.
    hidden = result.get('hidden_role') or {}
    job_model.hidden_role_score = hidden.get('score')
    job_model.hidden_role_breakdown = json.dumps({
        'breakdown': hidden.get('breakdown'),
        'weights': hidden.get('weights'),
        'reasons': hidden.get('reasons'),
        'summary': hidden.get('summary'),
    }) if hidden else None
    job_model.hidden_role_reason = hidden.get('summary')

    discovery = result.get('discovery') or {}
    job_model.discovery_score = discovery.get('score')
    job_model.discovery_breakdown = json.dumps({
        'breakdown': discovery.get('breakdown'),
        'weights': discovery.get('weights'),
        'reasons': discovery.get('reasons'),
    }) if discovery else None

    # Why the priority score came out the way it did — the component split,
    # including whether the hidden/discovery bonuses were gated off by a low
    # candidate match.
    priority_detail = result.get('priority_detail') or {}
    job_model.priority_breakdown = (
        json.dumps(priority_detail) if priority_detail else None
    )

    # How much of the score could actually be measured. 90% of stored jobs
    # have descriptions too thin to check requirements, which pins their match
    # score into a narrow band — storing the confidence makes that visible
    # instead of leaving the compression unexplained.
    job_model.match_confidence = result.get('match_confidence')
    # How much of the match score rested on evidence. Drives the priority
    # blend and the honesty floor, so it is stored for debuggability.
    job_model.match_measured_weight = result.get('match_measured_weight')
    sm = (result.get('match') or {}).get('skills_matrix') or {}
    if sm.get('matrix'):
        job_model.skill_gap_matrix = json.dumps(sm['matrix'])

    # Competition is intentionally NOT derived from the scoring engine; it is
    # captured by the source adapter when legitimate data exists and persisted
    # via the updater. Nothing here invents applicant counts.
    return job_model
