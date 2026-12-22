"""Confidence-aware priority calibration (V2 §15/§17).

The problem this calibration solves, measured on the live pool: the five
text-dependent match dimensions hold 0.85 of the weight and all clamp to 50
when a posting has no usable description, leaving only `role` (.10) and
`location` (.05) live. The score collapses to

    42.5 + 0.10*role + 0.05*location   ->   53..58

and 132 of 279 visible jobs scored *exactly* 58. 253 of 279 (90%) have no
usable description, so they were unrankable against each other.

The fix deliberately does **not** inflate the match score — that would
fabricate confidence. Instead the *ranking* adapts: where fit is unmeasurable,
weight moves onto signals known for every job (posting freshness, discovery),
and the negative bands are withheld because a low score caused by missing
evidence is not evidence of a bad job.

These tests pin the four guarantees:

1. The confidence split happens at the right threshold, and both blends
   sum to 1.0.
2. The honesty floor: a posting we could not read is never labelled
   LOW PRIORITY or SKIP.
3. The Hidden Role gate survives the rewrite — an obscure job with a weak fit
   still cannot climb.
4. Every score stays inside 0..100, and band thresholds stay ordered.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import Config  # noqa: E402
from services.matching import DIMENSIONS, evaluate_job  # noqa: E402
from services.priority import (  # noqa: E402
    ACTIONS, REC_APPLY_NOW, REC_HIGH_PRIORITY, REC_LOW_PRIORITY, REC_REVIEW,
    REC_SKIP, application_priority, blend_for, is_confident,
    recommendation_for,
)
from services.ranking import score_job  # noqa: E402

THRESHOLD = Config.PRIORITY_CONFIDENCE_MIN_WEIGHT


def _now():
    return datetime.now(timezone.utc)


REAL_DESCRIPTION = (
    'You will build ETL and ELT data pipelines, maintain our data warehouse '
    'and data marts, write SSIS packages, do data modeling with a star '
    'schema, and work in SQL Server and Azure. Requirements: a Bachelor or '
    'Master degree in Computer Science. 0-2 years of experience. We offer '
    'visa sponsorship. '
) * 3


def job(**overrides):
    base = {
        'title': 'Data Engineer I',
        'company': 'Insurance Mutual',
        'location': 'Cedar Rapids, IA',
        'description': REAL_DESCRIPTION,
        'date_posted': _now() - timedelta(days=2),
        'job_type': 'full-time',
        'source': 'greenhouse',
        'application_url': 'https://example.com/apply/1',
        'application_url_status': 'verified',
        'source_count': 1,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# 1. The confidence split
# ---------------------------------------------------------------------------
class MeasuredWeightTests(unittest.TestCase):
    """`matching` must report how much of the score rested on evidence."""

    def test_full_description_measures_nearly_everything(self):
        result = evaluate_job(job())
        self.assertGreaterEqual(result['measured_weight'], 0.90)
        self.assertTrue(result['has_description'])
        for dim in ('skills', 'responsibilities', 'experience', 'education',
                    'role', 'location'):
            self.assertIn(dim, result['measured'])

    def test_thin_description_measures_only_title_and_location(self):
        result = evaluate_job(job(description='Data work.'))
        self.assertEqual(set(result['measured']), {'role', 'location'})
        self.assertAlmostEqual(result['measured_weight'], 0.15, places=4)
        self.assertFalse(result['has_description'])

    def test_empty_description_measures_only_title_and_location(self):
        for value in ('', None):
            with self.subTest(description=value):
                result = evaluate_job(job(description=value))
                self.assertAlmostEqual(result['measured_weight'], 0.15, places=4)

    def test_measured_weight_is_a_share_between_zero_and_one(self):
        for desc in ('', 'short', REAL_DESCRIPTION):
            with self.subTest(desc=desc[:12]):
                mw = evaluate_job(job(description=desc))['measured_weight']
                self.assertGreaterEqual(mw, 0.0)
                self.assertLessEqual(mw, 1.0)

    def test_unknown_authorization_is_excluded_from_measured(self):
        """It resolved to a flat 50 for every stored job — dead weight."""
        result = evaluate_job(job())
        if (result['authorization'] or {}).get('status') == 'unknown':
            self.assertNotIn('authorization', result['measured'])

    def test_dropping_dead_authorization_does_not_swing_the_score(self):
        """Redistribution removes dilution; it must not inflate.

        50 is the neutral value, so excluding an unknown authorization moves
        the total by only a point or two — the point is that a dimension we
        could not assess stops diluting the ones we could.
        """
        result = evaluate_job(job())
        weights = result['weights']
        naive = sum(result['breakdown'][d] * weights[d] for d in DIMENSIONS)
        self.assertLess(abs(result['score'] - naive), 6.0)


class ConfidenceSplitTests(unittest.TestCase):
    def test_threshold_boundary(self):
        self.assertFalse(is_confident(THRESHOLD - 0.01))
        self.assertTrue(is_confident(THRESHOLD))
        self.assertTrue(is_confident(THRESHOLD + 0.01))

    def test_unknown_measured_weight_defaults_to_confident(self):
        """Keeps every pre-existing caller behaving as before."""
        self.assertTrue(is_confident(None))
        self.assertEqual(blend_for(None)[1], 'confident')

    def test_blend_selection(self):
        self.assertEqual(blend_for(0.15)[1], 'low_confidence')
        self.assertEqual(blend_for(0.95)[1], 'confident')
        self.assertEqual(blend_for(1.0)[1], 'confident')
        self.assertEqual(blend_for(0.0)[1], 'low_confidence')

    def test_both_blends_sum_to_one(self):
        for name, blend in (('confident', Config.PRIORITY_BLEND_CONFIDENT),
                            ('low', Config.PRIORITY_BLEND_LOW_CONFIDENCE)):
            with self.subTest(blend=name):
                self.assertAlmostEqual(sum(blend.values()), 1.0, places=6)

    def test_both_blends_cover_the_same_components(self):
        self.assertEqual(set(Config.PRIORITY_BLEND_CONFIDENT),
                         set(Config.PRIORITY_BLEND_LOW_CONFIDENCE))

    def test_low_confidence_leans_less_on_match(self):
        self.assertLess(Config.PRIORITY_BLEND_LOW_CONFIDENCE['match'],
                        Config.PRIORITY_BLEND_CONFIDENT['match'])

    def test_low_confidence_leans_more_on_always_known_signals(self):
        """Freshness and discovery are known for every job."""
        lo = Config.PRIORITY_BLEND_LOW_CONFIDENCE
        hi = Config.PRIORITY_BLEND_CONFIDENT
        self.assertGreater(lo['freshness'], hi['freshness'])
        self.assertGreater(lo['discovery'], hi['discovery'])

    def test_discovery_carries_no_weight_when_fit_is_measurable(self):
        """Where fit can be judged it should decide; reachability is only a
        tiebreaker when fit cannot be judged."""
        self.assertEqual(Config.PRIORITY_BLEND_CONFIDENT['discovery'], 0.0)

    def test_mode_is_reported_for_debugging(self):
        lo = application_priority({'score': 60}, {'score': 60}, 60, job(),
                                  measured_weight=0.15, explain=True)
        hi = application_priority({'score': 60}, {'score': 60}, 60, job(),
                                  measured_weight=0.95, explain=True)
        self.assertEqual(lo['mode'], 'low_confidence')
        self.assertEqual(hi['mode'], 'confident')
        self.assertFalse(lo['confident'])
        self.assertTrue(hi['confident'])
        self.assertEqual(lo['blend'], Config.PRIORITY_BLEND_LOW_CONFIDENCE)

    def test_measured_weight_is_taken_from_the_match_result(self):
        """Callers should not have to pass it separately."""
        detail = application_priority(
            {'score': 60, 'measured_weight': 0.15}, {'score': 60}, 60, job(),
            explain=True,
        )
        self.assertEqual(detail['mode'], 'low_confidence')

    def test_explicit_measured_weight_wins_over_the_match_result(self):
        detail = application_priority(
            {'score': 60, 'measured_weight': 0.15}, {'score': 60}, 60, job(),
            measured_weight=0.95, explain=True,
        )
        self.assertEqual(detail['mode'], 'confident')


class ConfidenceSplitEffectTests(unittest.TestCase):
    """The blend must actually change the ordering it was introduced to fix."""

    def _prio(self, mw, **kw):
        params = dict(match={'score': 58}, opportunity={'score': 58},
                      quality=54, job=job(**kw))
        return application_priority(measured_weight=mw, **params)

    def test_freshness_separates_otherwise_identical_thin_jobs(self):
        """The whole point: two jobs with the same pinned match score, one
        posted today and one three weeks ago, must not tie."""
        fresh = self._prio(0.15, date_posted=_now() - timedelta(hours=2))
        old = self._prio(0.15, date_posted=_now() - timedelta(days=21))
        self.assertGreater(fresh, old)
        self.assertGreaterEqual(fresh - old, 10)

    def test_freshness_separates_them_less_when_fit_is_known(self):
        """With evidence, fit should dominate and freshness should nudge."""
        spread_lo = (self._prio(0.15, date_posted=_now() - timedelta(hours=2))
                     - self._prio(0.15, date_posted=_now() - timedelta(days=21)))
        spread_hi = (self._prio(0.95, date_posted=_now() - timedelta(hours=2))
                     - self._prio(0.95, date_posted=_now() - timedelta(days=21)))
        self.assertGreater(spread_lo, spread_hi)

    def test_discovery_separates_thin_jobs_but_not_confident_ones(self):
        base = dict(match={'score': 58}, opportunity={'score': 58},
                    quality=54, job=job())
        lo_hi = application_priority(measured_weight=0.15, discovery=90, **base)
        lo_lo = application_priority(measured_weight=0.15, discovery=10, **base)
        hi_hi = application_priority(measured_weight=0.95, discovery=90, **base)
        hi_lo = application_priority(measured_weight=0.95, discovery=10, **base)
        self.assertGreater(lo_hi, lo_lo)
        self.assertEqual(hi_hi, hi_lo)


# ---------------------------------------------------------------------------
# 2. The honesty floor
# ---------------------------------------------------------------------------
class HonestyFloorTests(unittest.TestCase):
    """LOW PRIORITY and SKIP assert a poor target. We may only assert that
    about a posting we could actually read."""

    NEGATIVE_SCORES = (Config.PRIORITY_BAND_LOW, Config.PRIORITY_BAND_LOW - 1,
                       20, 5, 0)

    def test_low_confidence_never_lands_below_review(self):
        for score in self.NEGATIVE_SCORES:
            with self.subTest(score=score):
                action = recommendation_for(score, confident=False)['action']
                self.assertEqual(action, REC_REVIEW)

    def test_confident_jobs_can_be_labelled_negatively(self):
        self.assertEqual(
            recommendation_for(Config.PRIORITY_BAND_LOW, confident=True)['action'],
            REC_LOW_PRIORITY)
        self.assertEqual(recommendation_for(0, confident=True)['action'], REC_SKIP)

    def test_clamp_also_withholds_the_positive_bands(self):
        """The clamp is symmetric.

        A provisional job can reach APPLY NOW numerically on freshness and
        opportunity alone, having never had its requirements, skills or
        seniority checked. Labelling that "apply now" recommends an
        application on no evidence of fit, so it is held at REVIEW too.
        """
        for score in (100, 92, 80, 79, 70, 68):
            with self.subTest(score=score):
                self.assertEqual(
                    recommendation_for(score, confident=False)['action'],
                    REC_REVIEW)

    def test_review_itself_is_unchanged_by_the_clamp(self):
        for score in (67, 60, 56):
            with self.subTest(score=score):
                self.assertEqual(
                    recommendation_for(score, confident=False)['action'],
                    recommendation_for(score, confident=True)['action'])

    def test_floored_band_explains_itself(self):
        band = recommendation_for(10, confident=False)
        self.assertEqual(band['action'], REC_REVIEW)
        self.assertIn('read', band['reason'].lower())

    def test_default_applies_no_floor(self):
        """Existing single-argument callers keep their behaviour."""
        self.assertEqual(recommendation_for(10)['action'], REC_SKIP)
        self.assertEqual(recommendation_for(10, confident=None)['action'], REC_SKIP)

    def test_unscored_is_review_regardless_of_confidence(self):
        for confident in (True, False, None):
            with self.subTest(confident=confident):
                self.assertEqual(
                    recommendation_for(None, confident=confident)['action'],
                    REC_REVIEW)

    def test_floor_is_reachable_end_to_end(self):
        """A thin, stale, low-fit posting must come out REVIEW, not SKIP."""
        result = score_job(job(
            title='Regional Branch Coordinator',
            description='Coordinate the branch schedule.',
            date_posted=_now() - timedelta(days=25),
            location='Boston, MA', source='linkedin', source_count=5,
            application_url=None, application_url_status='unknown',
        ))
        self.assertFalse(result['priority_detail']['confident'])
        self.assertNotIn(result['application_recommendation'],
                         (REC_LOW_PRIORITY, REC_SKIP))


class EmptyNegativeBandTests(unittest.TestCase):
    """The expected consequence: on a pool of unreadable postings the two
    negative bands stay empty. That is correct, not a bug — and it must be
    caused by the floor, not by the thresholds being unreachable."""

    def test_negative_bands_are_reachable_for_confident_jobs(self):
        """The bands are not dead config — a readable poor fit still gets one."""
        seen = set()
        for score in range(0, 101):
            seen.add(recommendation_for(score, confident=True)['action'])
        self.assertEqual(seen, set(ACTIONS),
                         'every band must be reachable for an assessed job')

    def test_low_confidence_pool_yields_only_positive_bands(self):
        seen = {recommendation_for(s, confident=False)['action']
                for s in range(0, 101)}
        self.assertEqual(seen & {REC_LOW_PRIORITY, REC_SKIP}, set())
        self.assertIn(REC_REVIEW, seen)

    def test_a_mixed_pool_populates_the_negative_bands(self):
        """Once descriptions exist, LOW PRIORITY and SKIP fill in."""
        pool = [(10, False), (10, True), (20, True), (90, True), (60, False)]
        bands = [recommendation_for(s, confident=c)['action'] for s, c in pool]
        self.assertIn(REC_SKIP, bands)
        self.assertIn(REC_REVIEW, bands)
        self.assertIn(REC_APPLY_NOW, bands)


# ---------------------------------------------------------------------------
# 3. The Hidden Role match gate (must survive the blend rewrite)
# ---------------------------------------------------------------------------
class HiddenRoleGateTests(unittest.TestCase):
    GATE = Config.PRIORITY_BONUS_MIN_MATCH

    def _prio(self, match_score, mw=0.95, **kw):
        return application_priority({'score': match_score}, {'score': 50}, 50,
                                    job(), measured_weight=mw, **kw)

    def test_no_hidden_bonus_below_the_gate(self):
        for match in (0, 20, self.GATE - 1):
            with self.subTest(match=match):
                self.assertEqual(self._prio(match),
                                 self._prio(match, hidden_role=100))

    def test_hidden_bonus_applies_at_and_above_the_gate(self):
        self.assertGreater(self._prio(self.GATE, hidden_role=100),
                           self._prio(self.GATE))

    def test_gate_holds_in_the_low_confidence_blend_too(self):
        """The blend rewrite must not open a back door."""
        for match in (0, 20, self.GATE - 1):
            with self.subTest(match=match):
                self.assertEqual(self._prio(match, mw=0.15),
                                 self._prio(match, mw=0.15, hidden_role=100))

    def test_a_strong_fit_still_outranks_an_obscure_weak_one(self):
        strong = self._prio(90)
        obscure_weak = self._prio(30, mw=0.15, hidden_role=100, discovery=100)
        self.assertGreater(strong, obscure_weak)

    def test_hidden_bonus_cannot_reach_apply_now_from_a_weak_fit(self):
        weak = self._prio(20, mw=0.15, hidden_role=100, discovery=100)
        self.assertNotEqual(recommendation_for(weak, confident=False)['action'],
                            REC_APPLY_NOW)

    def test_gate_is_reported_in_the_explanation(self):
        detail = application_priority({'score': 10}, {'score': 60}, 60, job(),
                                      hidden_role=90, measured_weight=0.95,
                                      explain=True)
        self.assertTrue(detail['gated'])
        self.assertEqual(detail['components']['hidden_role'], 0.0)


# ---------------------------------------------------------------------------
# 4. Score ranges
# ---------------------------------------------------------------------------
class ScoreRangeTests(unittest.TestCase):
    def test_priority_is_bounded_across_extreme_inputs(self):
        for match in (0, 50, 100):
            for opp in (0, 100):
                for qual in (0, 100):
                    for mw in (0.0, 0.15, 0.5, 1.0):
                        with self.subTest(match=match, opp=opp, qual=qual, mw=mw):
                            value = application_priority(
                                {'score': match}, {'score': opp}, qual, job(),
                                hidden_role=100, discovery=100,
                                measured_weight=mw,
                            )
                            self.assertGreaterEqual(value, 0)
                            self.assertLessEqual(value, 100)

    def test_priority_is_bounded_with_missing_inputs(self):
        for args in (({}, {}, None), (None, None, None),
                     ({'score': None}, {'score': None}, None)):
            with self.subTest(args=args):
                value = application_priority(*args, job())
                self.assertGreaterEqual(value, 0)
                self.assertLessEqual(value, 100)

    def test_all_four_scores_stay_in_range_end_to_end(self):
        cases = [
            job(),
            job(description=''),
            job(description='x'),
            job(title='', company='', location='', description=''),
            job(date_posted=None),
            job(source=None, source_count=None),
        ]
        for index, case in enumerate(cases):
            with self.subTest(case=index):
                r = score_job(case)
                for key in ('candidate_match_score', 'opportunity_score',
                            'job_quality_score', 'hidden_role_score',
                            'discovery_score', 'application_priority_score'):
                    value = r[key]
                    self.assertIsNotNone(value, key)
                    self.assertGreaterEqual(value, 0, key)
                    self.assertLessEqual(value, 100, key)
                self.assertGreaterEqual(r['final_score'], 0)
                self.assertLessEqual(r['final_score'], 100)

    def test_recommendation_is_always_a_known_band(self):
        for case in (job(), job(description=''), job(date_posted=None)):
            self.assertIn(score_job(case)['application_recommendation'], ACTIONS)

    def test_monotonic_in_candidate_match(self):
        """Holding everything else equal, more fit must never score lower."""
        for mw in (0.15, 0.95):
            values = [application_priority({'score': m}, {'score': 60}, 60,
                                           job(), measured_weight=mw)
                      for m in range(0, 101, 10)]
            with self.subTest(mw=mw):
                self.assertEqual(values, sorted(values))

    def test_monotonic_in_opportunity_and_quality(self):
        for key in ('opp', 'qual'):
            values = []
            for v in range(0, 101, 20):
                opp = {'score': v if key == 'opp' else 50}
                qual = v if key == 'qual' else 50
                values.append(application_priority({'score': 60}, opp, qual,
                                                   job(), measured_weight=0.95))
            with self.subTest(key=key):
                self.assertEqual(values, sorted(values))


class SeparationSurvivesCalibrationTests(unittest.TestCase):
    """The Phase 4 separation guarantees must hold after the rewrite."""

    def test_final_score_still_ignores_hidden_and_discovery(self):
        from services.ranking import final_score
        result = score_job(job())
        self.assertEqual(
            result['final_score'],
            final_score(result['candidate_match_score'],
                        result['opportunity_score'],
                        result['job_quality_score']),
        )

    def test_final_score_is_unaffected_by_the_confidence_blend(self):
        """The blend changes priority only — final_score must not move."""
        from services.ranking import final_score
        for case in (job(), job(description='')):
            r = score_job(case)
            self.assertEqual(
                r['final_score'],
                final_score(r['candidate_match_score'], r['opportunity_score'],
                            r['job_quality_score']))

    def test_reachability_does_not_move_candidate_match(self):
        base = score_job(job())
        # Another non-preferred, non-hub state. A hub metro (Boston) is no
        # longer a pure reachability case: deprioritising the eight hubs is
        # the user's stated location preference (2026-10-28), so it moves
        # the location dimension of fit by design.
        for overrides in ({'source': 'linkedin'}, {'source_count': 9},
                          {'location': 'Hartford, CT'}):
            with self.subTest(overrides=overrides):
                self.assertEqual(
                    base['candidate_match_score'],
                    score_job(job(**overrides))['candidate_match_score'],
                )

    def test_priority_mode_is_persisted_in_the_result(self):
        thin = score_job(job(description=''))
        full = score_job(job())
        self.assertEqual(thin['priority_mode'], 'low_confidence')
        self.assertEqual(full['priority_mode'], 'confident')
        self.assertLess(thin['match_measured_weight'],
                        full['match_measured_weight'])


if __name__ == '__main__':
    unittest.main()
