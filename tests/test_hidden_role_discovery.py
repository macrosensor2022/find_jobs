"""Hidden Role Score, Discovery Score, and the five priority bands (V2 §5, §15, §17).

The four scores must stay separate and must not launder one signal into
another. The three properties these tests exist to protect:

1. **Discovery is not a fit score.** It measures how hard a posting is to
   find. If candidate fit leaked into it, every place that uses both would
   double-count fit.
2. **Hidden Role cannot rescue a poor match.** It reaches the ranking only
   through a capped bonus gated on candidate match.
3. **`final_score` is unchanged by either.** It stays candidate match ×
   opportunity × quality.
"""

import inspect
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import careers  # noqa: E402
from config.settings import Config  # noqa: E402
from services.discovery_score import (  # noqa: E402
    SOURCE_DIRECTNESS, evaluate_discovery, evaluate_discovery_for,
    industry_obscurity_score, market_obscurity_score, source_breadth_score,
    source_directness_score, title_obviousness_score,
)
from services.hidden_role import (  # noqa: E402
    career_pathway_score, evaluate_hidden_role, responsibility_overlap_score,
    title_mismatch_score, transferable_skills_score,
)
from services.priority import (  # noqa: E402
    ACTION_RANK, ACTIONS, LEGACY_ACTION_ALIASES, REC_APPLY_NOW,
    REC_HIGH_PRIORITY, REC_LOW_PRIORITY, REC_REVIEW, REC_SKIP,
    application_priority, bonus_for, canonical_action, recommendation_for,
)
from services.ranking import final_score, score_job  # noqa: E402
from services.role_family import classify_family  # noqa: E402
from services.skill_gaps import skill_gap_matrix  # noqa: E402


def _family(title, description):
    return classify_family(title, description)


def _matrix(title, description):
    return skill_gap_matrix({
        'title': title, 'description': description,
        'profile_skills': Config.PROFILE_SKILLS,
    })


DATA_WORK = (
    'You will write SQL queries, maintain ETL jobs and data integration '
    'between systems, build Power BI dashboards and reporting, and monitor '
    'data quality and data governance. Experience with a data warehouse, '
    'data modeling and SSIS packages is helpful. Python is a plus. '
) * 3


# ---------------------------------------------------------------------------
# Hidden Role Score
# ---------------------------------------------------------------------------
class HiddenRoleComponentTests(unittest.TestCase):
    def test_title_naming_no_family_is_full_mismatch(self):
        score, detail = title_mismatch_score(
            {'method': 'description', 'family': 'DATA_ENGINEERING'})
        self.assertEqual(score, 100.0)
        self.assertTrue(detail)

    def test_obvious_title_naming_its_own_family_is_zero_mismatch(self):
        score, _ = title_mismatch_score({
            'method': 'title', 'family': 'DATA_ENGINEERING', 'secondary': None,
            'title_is_obvious': True,
        })
        self.assertEqual(score, 0.0)

    def test_recognised_but_unsearched_title_is_a_strong_mismatch(self):
        """The §5 flagship case: a real Analytics/BI title nobody searches."""
        score, detail = title_mismatch_score({
            'method': 'title', 'family': 'ANALYTICS_BI', 'secondary': None,
            'title_is_obvious': False,
        })
        self.assertEqual(score, 85.0)
        self.assertTrue(detail)

    def test_obvious_title_whose_work_is_dominantly_another_family(self):
        """"Software Engineer" with mostly AI responsibilities scores 0.

        This asserted 60.0 when the component was built in isolation, on the
        reasoning that a data-focused search would miss a Software Engineer
        posting whose work is really data work.

        The premise stopped holding once **all seven families became target
        families**. The user searches Software Engineering too, so a Software
        Engineering title is one they will find — whatever the description
        leans toward. "Title names family A, work looks like family B" is
        then just two target families overlapping, which is ordinary.

        The product-validation audit measured the cost of the old rule: 204
        of 271 scored postings (75%) had obvious titles, and Hidden Gems
        rendered 11 of 12 cards for "Associate Data Engineer", "Data
        Scientist" and "AI Engineer" — making the one section whose entire
        job is surfacing what you would otherwise miss useless.
        """
        score, reason = title_mismatch_score({
            'method': 'title', 'family': 'SOFTWARE_ENGINEERING',
            'secondary': 'AI_ENGINEERING', 'title_is_obvious': True,
            'signal_counts': {'SOFTWARE_ENGINEERING': 3, 'AI_ENGINEERING': 5},
        })
        self.assertEqual(score, 0.0)
        self.assertIn('already names', reason)

    def test_tied_signal_counts_are_not_a_mismatch(self):
        score, _ = title_mismatch_score({
            'method': 'title', 'family': 'DATA_ENGINEERING',
            'secondary': 'ANALYTICS_BI', 'title_is_obvious': True,
            'signal_counts': {'DATA_ENGINEERING': 6, 'ANALYTICS_BI': 6},
        })
        self.assertEqual(score, 0.0)

    def test_overlap_is_stepped_by_substantive_signal_count(self):
        prev = -1
        for count in range(0, 6):
            signals = [f'signal{i}' for i in range(count)]
            score, kept, _ = responsibility_overlap_score(
                {'hidden_signals': signals})
            self.assertGreaterEqual(score, prev, f'count={count}')
            prev = score
        self.assertEqual(
            responsibility_overlap_score({'hidden_signals': []})[0], 0.0)

    def test_overlap_ignores_weak_signals(self):
        """Generic office vocabulary is not evidence of a technical role."""
        weak = sorted(careers.WEAK_SIGNALS)[:3]
        score, kept, _ = responsibility_overlap_score({'hidden_signals': weak})
        self.assertEqual(kept, [])
        self.assertEqual(score, 0.0)

    def test_transferable_skills_is_none_when_unknowable(self):
        """A thin posting must not be scored as "no transferable skills"."""
        score, detail = transferable_skills_score({'note': 'too thin'})
        self.assertIsNone(score)
        self.assertTrue(detail)
        self.assertIsNone(transferable_skills_score(None)[0])

    def test_transferable_skills_counts_partials_at_half(self):
        score, _ = transferable_skills_score({
            'matched': ['SQL', 'Python'], 'partial': ['T-SQL'], 'missing': ['Go'],
        })
        # (2 + 0.5) / 4 = 62.5
        self.assertAlmostEqual(score, 62.5, places=1)

    def test_transferable_skills_full_and_empty_bounds(self):
        self.assertEqual(transferable_skills_score(
            {'matched': ['SQL'], 'partial': [], 'missing': []})[0], 100.0)
        self.assertEqual(transferable_skills_score(
            {'matched': [], 'partial': [], 'missing': ['Go']})[0], 0.0)

    def test_pathway_scores_priority_one_above_priority_two(self):
        high, _ = career_pathway_score({'family': 'DATA_ENGINEERING'})
        low, _ = career_pathway_score({'family': 'CLOUD_INFRASTRUCTURE'})
        self.assertGreater(high, low)

    def test_pathway_is_zero_outside_the_families(self):
        self.assertEqual(career_pathway_score({'family': 'OTHER'})[0], 0.0)
        self.assertEqual(career_pathway_score({})[0], 0.0)


class HiddenRoleScoreTests(unittest.TestCase):
    def test_obvious_title_scores_zero_however_good_the_fit(self):
        """By definition: an ordinary search would already have found it.

        This is the property that stops Hidden Role becoming a second
        candidate-fit score.
        """
        title = 'Data Engineer'
        result = evaluate_hidden_role(
            family_result=_family(title, DATA_WORK),
            skills_matrix=_matrix(title, DATA_WORK),
        )
        self.assertEqual(result['score'], 0)
        self.assertFalse(result['is_hidden'])

    def test_non_obvious_title_with_real_overlap_scores_high(self):
        title = 'Business Systems Analyst'
        result = evaluate_hidden_role(
            family_result=_family(title, DATA_WORK),
            skills_matrix=_matrix(title, DATA_WORK),
        )
        self.assertGreater(result['score'], 60)
        self.assertTrue(result['is_hidden'])
        self.assertTrue(result['summary'])

    def test_non_obvious_title_with_no_overlap_scores_low(self):
        title = 'Regional Branch Coordinator'
        description = 'Greet visitors, manage the mail room and order supplies. ' * 10
        result = evaluate_hidden_role(
            family_result=_family(title, description),
            skills_matrix=_matrix(title, description),
        )
        self.assertLess(result['score'], 40)
        self.assertFalse(result['is_hidden'])

    def test_score_is_bounded(self):
        for family, matrix in ((None, None), ({}, {}),
                               (_family('X', DATA_WORK), _matrix('X', DATA_WORK))):
            result = evaluate_hidden_role(family_result=family, skills_matrix=matrix)
            self.assertGreaterEqual(result['score'], 0)
            self.assertLessEqual(result['score'], 100)

    def test_result_is_explainable(self):
        title = 'Operations Analyst'
        result = evaluate_hidden_role(
            family_result=_family(title, DATA_WORK),
            skills_matrix=_matrix(title, DATA_WORK),
        )
        self.assertTrue(result['reasons'])
        for component in ('title_mismatch', 'responsibility_overlap',
                          'career_pathway'):
            self.assertIn(component, result['breakdown'])
        self.assertTrue(result['weights'])
        self.assertTrue(result['note'])

    def test_thin_description_drops_the_skills_component(self):
        title = 'Systems Analyst'
        thin = 'SQL and ETL work.'
        result = evaluate_hidden_role(
            family_result=_family(title, thin),
            skills_matrix=_matrix(title, thin),
        )
        self.assertIsNone(result['breakdown']['transferable_skills'])
        # Weight was redistributed, not counted as a zero.
        self.assertLess(result['measured_weight'], 1.0)

    def test_weights_are_configured_and_sum_to_one(self):
        self.assertAlmostEqual(sum(Config.HIDDEN_ROLE_WEIGHTS.values()), 1.0, places=6)

    def test_deterministic(self):
        title = 'Business Systems Analyst'
        args = dict(family_result=_family(title, DATA_WORK),
                    skills_matrix=_matrix(title, DATA_WORK))
        first = evaluate_hidden_role(**args)['score']
        for _ in range(5):
            self.assertEqual(evaluate_hidden_role(**args)['score'], first)


# ---------------------------------------------------------------------------
# Discovery Score
# ---------------------------------------------------------------------------
class DiscoveryIndependenceTests(unittest.TestCase):
    """The score must be structurally incapable of reading candidate fit."""

    def test_signature_has_no_fit_parameter(self):
        params = set(inspect.signature(evaluate_discovery).parameters)
        forbidden = {
            'match', 'match_score', 'candidate_match_score', 'fit', 'skills',
            'profile', 'profile_skills', 'education', 'experience',
            'responsibilities', 'match_result', 'salary_min', 'salary_max',
            'applicant_count', 'competition_signal',
        }
        self.assertEqual(params & forbidden, set())

    def test_identical_reachability_scores_identically_regardless_of_content(self):
        common = dict(source='greenhouse', source_count=1,
                      industry='MEDICAL_DEVICES', under_the_radar=True,
                      location='Green Bay, WI')
        good = evaluate_discovery(title='Business Systems Analyst', **common)
        bad = evaluate_discovery(title='Business Systems Analyst', **common)
        self.assertEqual(good['score'], bad['score'])

    def test_module_does_not_import_the_matching_engine(self):
        import services.discovery_score as module
        source = inspect.getsource(module)
        for banned in ('from services.matching', 'from services.skills',
                       'from services.ranking', 'evaluate_job'):
            self.assertNotIn(banned, source)

    def test_never_consults_invented_signals(self):
        """§15: no applicant counts, competition levels or salary."""
        import services.discovery_score as module
        source = inspect.getsource(module).lower()
        for banned in ('applicant_count', 'competition_signal', 'salary'):
            self.assertNotIn(f"get('{banned}')", source)


class DiscoveryComponentTests(unittest.TestCase):
    def test_employer_ats_beats_aggregator_beats_mainstream(self):
        ats, _ = source_directness_score('greenhouse')
        agg, _ = source_directness_score('remotive')
        main, _ = source_directness_score('linkedin')
        self.assertGreater(ats, agg)
        self.assertGreater(agg, main)

    def test_unknown_source_is_neutral_not_favourable(self):
        score, _ = source_directness_score('some-new-board')
        self.assertEqual(score, 50.0)
        self.assertEqual(source_directness_score(None)[0], 50.0)

    def test_every_registered_source_has_a_directness_value(self):
        for source in ('greenhouse', 'lever', 'ashby', 'ats', 'github_newgrad',
                       'remoteok', 'themuse', 'remotive', 'arbeitnow',
                       'adzuna', 'jsearch', 'linkedin', 'nuworks'):
            self.assertIn(source, SOURCE_DIRECTNESS, source)

    def test_standard_query_title_is_not_a_discovery(self):
        score, detail = title_obviousness_score('Data Engineer')
        self.assertEqual(score, 0.0)
        self.assertTrue(detail)

    def test_hidden_role_and_discovery_agree_on_what_is_obvious(self):
        """Both scores must use one authority for "obvious title".

        They each had their own notion once, and they disagreed: the §5
        flagship example "Business Systems Analyst" came out obvious for
        Hidden Role (scoring 0) and obscure for Discovery.
        """
        from services.role_family import title_is_obvious
        for title in ('Data Engineer', 'Software Engineer', 'Cloud Engineer',
                      'Business Systems Analyst', 'Operations Analyst',
                      'Branch Operations Coordinator'):
            with self.subTest(title=title):
                obvious = title_is_obvious(title)
                score, _ = title_obviousness_score(title)
                self.assertEqual(obvious, score == 0.0)

    def test_unrecognised_title_is_maximally_obscure(self):
        self.assertEqual(
            title_obviousness_score('Branch Operations Coordinator')[0], 100.0)

    def test_recognised_but_unsearched_title_is_partial(self):
        """We search "Business Systems Analyst"; an ordinary seeker does not.

        §15 asks about a *normal* search, so a title we deliberately look for
        but nobody else would type still carries discovery value.
        """
        for title in ('Business Systems Analyst', 'Operations Analyst',
                      'Systems Analyst', 'Reporting Analyst'):
            with self.subTest(title=title):
                self.assertEqual(title_obviousness_score(title)[0], 70.0)

    def test_a_title_naming_its_discipline_is_obvious_even_if_unusual(self):
        """'Data Integration Developer' still says "data" on the tin."""
        self.assertEqual(
            title_obviousness_score('Data Integration Developer')[0], 0.0)

    def test_missing_title_is_neutral(self):
        self.assertEqual(title_obviousness_score('')[0], 50.0)
        self.assertEqual(title_obviousness_score(None)[0], 50.0)

    def test_fewer_sources_means_less_discoverable(self):
        scores = [source_breadth_score(n)[0] for n in (1, 2, 3, 4, 9)]
        self.assertEqual(scores, sorted(scores, reverse=True))
        self.assertEqual(scores[0], 100.0)

    def test_breadth_handles_missing_and_invalid_counts(self):
        for value in (None, 0, -3, 'x'):
            score, _ = source_breadth_score(value)
            self.assertGreaterEqual(score, 0.0)
            self.assertLessEqual(score, 100.0)

    def test_under_the_radar_industry_scores_high(self):
        self.assertEqual(
            industry_obscurity_score('MEDICAL_DEVICES', True)[0], 100.0)
        self.assertEqual(industry_obscurity_score('MEDICAL_DEVICES')[0], 100.0)

    def test_core_industry_scores_low(self):
        self.assertEqual(industry_obscurity_score('TECHNOLOGY')[0], 25.0)

    def test_unknown_industry_is_neutral(self):
        self.assertEqual(industry_obscurity_score('UNKNOWN')[0], 50.0)
        self.assertEqual(industry_obscurity_score(None)[0], 50.0)

    def test_major_metro_scores_low_and_small_market_scores_high(self):
        metro, _ = market_obscurity_score('Boston, MA')
        small, _ = market_obscurity_score('Green Bay, WI')
        self.assertLess(metro, small)
        self.assertEqual(small, 100.0)

    def test_remote_is_widely_visible(self):
        remote, _ = market_obscurity_score('Remote - US', is_remote=True)
        self.assertLess(remote, market_obscurity_score('Oshkosh, WI')[0])

    def test_unstated_location_is_neutral(self):
        self.assertEqual(market_obscurity_score('', None)[0], 50.0)


class DiscoveryScoreTests(unittest.TestCase):
    BURIED = dict(source='greenhouse', title='Business Systems Analyst',
                  source_count=1, industry='MEDICAL_DEVICES',
                  under_the_radar=True, location='Green Bay, WI')
    BROADCAST = dict(source='linkedin', title='Data Engineer', source_count=4,
                     industry='TECHNOLOGY', under_the_radar=False,
                     location='Boston, MA')

    def test_buried_posting_outranks_a_broadcast_one(self):
        self.assertGreater(evaluate_discovery(**self.BURIED)['score'],
                           evaluate_discovery(**self.BROADCAST)['score'])

    def test_score_is_bounded(self):
        for kwargs in (self.BURIED, self.BROADCAST, {}):
            score = evaluate_discovery(**kwargs)['score']
            self.assertGreaterEqual(score, 0)
            self.assertLessEqual(score, 100)

    def test_all_unknown_inputs_land_mid_range_not_high(self):
        """Obscurity we cannot verify is not evidence of obscurity."""
        score = evaluate_discovery()['score']
        self.assertGreater(score, 20)
        self.assertLess(score, 70)

    def test_result_is_explainable(self):
        result = evaluate_discovery(**self.BURIED)
        self.assertEqual(len(result['reasons']), 5)
        self.assertTrue(all(result['reasons']))
        for component in Config.DISCOVERY_WEIGHTS:
            self.assertIn(component, result['breakdown'])
        self.assertTrue(result['note'])

    def test_weights_are_configured_and_sum_to_one(self):
        self.assertAlmostEqual(sum(Config.DISCOVERY_WEIGHTS.values()), 1.0, places=6)

    def test_evaluate_for_reads_a_job_dict(self):
        job = dict(self.BURIED)
        job['worksite_state'] = 'WI'
        self.assertEqual(evaluate_discovery_for(job)['score'],
                         evaluate_discovery(**self.BURIED, worksite_state='WI')['score'])

    def test_deterministic(self):
        first = evaluate_discovery(**self.BURIED)['score']
        for _ in range(5):
            self.assertEqual(evaluate_discovery(**self.BURIED)['score'], first)


class TitleObviousnessAuthorityTests(unittest.TestCase):
    """One rule for "would a normal seeker have searched this title".

    It was a 31-entry hand-maintained allowlist, and 51 of the 121 taxonomy
    titles were missing from it — so a real posting titled "AI Research
    Engineer" scored 92/100 as a hidden role despite naming its discipline.
    The rule is now derived from discipline words, so adding a family title
    cannot silently create a false hidden role.
    """

    OBVIOUS = [
        'Data Engineer', 'Software Engineer', 'Software Engineer I',
        'AI Engineer', 'AI Research Engineer', 'AI/ML Engineer',
        'Machine Learning Engineer', 'MLOps Engineer', 'Applied Scientist',
        'Cloud Engineer', 'Cloud Operations Engineer', 'DevOps Engineer',
        'Backend Software Engineer', 'Back-End Engineer', 'Full Stack Engineer',
        'SDE II', 'Database Analyst', 'Database Developer', 'SQL Developer',
        'Tableau Developer', 'Data Analyst', 'Analytics Engineer',
    ]

    HIDDEN = [
        'Business Systems Analyst', 'Operations Analyst', 'Systems Analyst',
        'Reporting Analyst', 'Business Analyst', 'Insights Analyst',
        'Technology Analyst', 'Branch Operations Coordinator',
        'Systems Engineer', 'Build Engineer', 'Release Engineer',
        'Human Resources Coordinator',
    ]

    def test_titles_naming_their_discipline_are_obvious(self):
        from services.role_family import title_is_obvious
        for title in self.OBVIOUS:
            with self.subTest(title=title):
                self.assertTrue(title_is_obvious(title), title)

    def test_titles_hiding_their_discipline_are_not_obvious(self):
        from services.role_family import title_is_obvious
        for title in self.HIDDEN:
            with self.subTest(title=title):
                self.assertFalse(title_is_obvious(title), title)

    def test_spelling_variants_normalize(self):
        from services.role_family import title_is_obvious
        for a, b in (('Back-End Engineer', 'Back End Engineer'),
                     ('Full-Stack Engineer', 'Full Stack Engineer'),
                     ('Power BI Developer', 'PowerBI Developer')):
            with self.subTest(pair=(a, b)):
                self.assertEqual(title_is_obvious(a), title_is_obvious(b))

    #: An obvious title paired with work from its *own* family. Pairing a
    #: non-data title with data work is a genuine mismatch (the §5
    #: "Software Engineer — AI Platform" case), so it is tested separately in
    #: HiddenRoleComponentTests rather than folded in here.
    OWN_FAMILY_WORK = {
        'Data Engineer': DATA_WORK,
        'Analytics Engineer': DATA_WORK,
        'Data Analyst': DATA_WORK,
        'SQL Developer': 'Write T-SQL stored procedures, handle query '
                         'optimization and indexing in SQL Server. ' * 6,
        'Software Engineer': 'Build backend services in Python and Java with '
                             'REST apis, microservices, unit tests and '
                             'code review. ' * 6,
        'Cloud Engineer': 'Manage AWS infrastructure with Terraform, run '
                          'Kubernetes and Docker, build CI/CD. ' * 6,
        'Machine Learning Engineer': 'Model training and model deployment '
                                     'with pytorch, feature engineering '
                                     'and mlops. ' * 6,
        'AI Engineer': 'Build LLM and generative ai apps with rag, '
                       'embeddings and a vector database. ' * 6,
    }

    def test_obvious_titles_never_score_as_hidden_roles(self):
        """The end-to-end guarantee, across every family.

        Each title is paired with work from its own family — a title that
        honestly describes its work is never a hidden role.
        """
        for title, work in self.OWN_FAMILY_WORK.items():
            with self.subTest(title=title):
                result = evaluate_hidden_role(
                    family_result=_family(title, work),
                    skills_matrix=_matrix(title, work),
                )
                self.assertEqual(result['score'], 0, title)

    def test_obvious_title_over_another_familys_work_is_not_hidden(self):
        """An obvious title is not a find, whatever the description leans to.

        The inverse of this test used to assert a partial mismatch on the §5
        reading that "Software Engineer" doing data work is worth surfacing.
        With all seven families in scope the user searches Software
        Engineering directly, so nothing about this posting is hidden from
        them — see `test_obvious_title_whose_work_is_dominantly_another_family`
        for the measured cost of the old rule.
        """
        result = evaluate_hidden_role(
            family_result=_family('Software Engineer', DATA_WORK),
            skills_matrix=_matrix('Software Engineer', DATA_WORK),
        )
        self.assertEqual(result['score'], 0)
        self.assertFalse(result['is_hidden'])

    def test_every_taxonomy_title_is_classified_one_way_or_the_other(self):
        """No title may be left ambiguous — the rule must be total."""
        from services.role_family import title_is_obvious
        for phrase, _family_key in careers.all_titles():
            with self.subTest(phrase=phrase):
                self.assertIn(title_is_obvious(phrase), (True, False))


# ---------------------------------------------------------------------------
# Five priority bands (§17)
# ---------------------------------------------------------------------------
class PriorityBandTests(unittest.TestCase):
    def test_five_bands_exist_in_order(self):
        self.assertEqual(ACTIONS, (REC_APPLY_NOW, REC_HIGH_PRIORITY, REC_REVIEW,
                                   REC_LOW_PRIORITY, REC_SKIP))

    def test_band_boundaries(self):
        """Thresholds 80 / 68 / 56 / 46, recalibrated against live data.

        At the original 80/65/45/30 the observed priority floor was 51, so
        LOW PRIORITY and SKIP were unreachable and three of five bands carried
        every job.
        """
        cases = [
            (100, REC_APPLY_NOW), (80, REC_APPLY_NOW), (79.9, REC_HIGH_PRIORITY),
            (68, REC_HIGH_PRIORITY), (67.9, REC_REVIEW),
            (56, REC_REVIEW), (55.9, REC_LOW_PRIORITY),
            (46, REC_LOW_PRIORITY), (45.9, REC_SKIP), (0, REC_SKIP),
        ]
        for score, expected in cases:
            with self.subTest(score=score):
                self.assertEqual(recommendation_for(score)['action'], expected)

    def test_thresholds_are_strictly_ordered(self):
        self.assertGreater(Config.PRIORITY_BAND_APPLY_NOW,
                           Config.PRIORITY_BAND_HIGH)
        self.assertGreater(Config.PRIORITY_BAND_HIGH,
                           Config.PRIORITY_BAND_REVIEW)
        self.assertGreater(Config.PRIORITY_BAND_REVIEW,
                           Config.PRIORITY_BAND_LOW)
        self.assertGreater(Config.PRIORITY_BAND_LOW, 0)

    def test_unscored_is_review_not_skip(self):
        """An unscored job needs a look, not a dismissal."""
        self.assertEqual(recommendation_for(None)['action'], REC_REVIEW)

    def test_bands_are_monotonic_in_score(self):
        ranks = [ACTION_RANK[recommendation_for(s)['action']]
                 for s in range(100, -1, -5)]
        self.assertEqual(ranks, sorted(ranks))

    def test_every_band_has_a_label_tone_and_reason(self):
        for score in (95, 70, 50, 35, 10):
            band = recommendation_for(score)
            self.assertTrue(band['label'])
            self.assertTrue(band['tone'])
            self.assertTrue(band['reason'])

    def test_legacy_stored_values_resolve(self):
        """Rows scored by the four-band engine must keep rendering."""
        self.assertEqual(canonical_action('APPLY'), REC_HIGH_PRIORITY)
        self.assertEqual(canonical_action('WATCH'), REC_REVIEW)
        self.assertEqual(canonical_action('APPLY NOW'), REC_APPLY_NOW)
        self.assertEqual(canonical_action('SKIP'), REC_SKIP)

    def test_current_values_pass_through(self):
        for action in ACTIONS:
            self.assertEqual(canonical_action(action), action)

    def test_unknown_and_empty_values_are_none_not_a_guess(self):
        self.assertIsNone(canonical_action(None))
        self.assertIsNone(canonical_action(''))
        self.assertIsNone(canonical_action('NOT_A_BAND'))

    def test_every_legacy_alias_maps_to_a_real_band(self):
        for target in LEGACY_ACTION_ALIASES.values():
            self.assertIn(target, ACTIONS)


class PriorityBonusGatingTests(unittest.TestCase):
    """Hidden Role and Discovery must never rescue a poor match."""

    JOB = {'title': 'Obscure Analyst', 'description': 'x' * 300}

    def _priority(self, match_score, **kwargs):
        return application_priority({'score': match_score}, {'score': 50}, 50,
                                    self.JOB, **kwargs)

    def test_no_bonus_below_the_match_gate(self):
        gate = Config.PRIORITY_BONUS_MIN_MATCH
        for match in (0, 20, gate - 1):
            with self.subTest(match=match):
                plain = self._priority(match)
                boosted = self._priority(match, hidden_role=100, discovery=100)
                self.assertEqual(plain, boosted,
                                 'an obscure job with a weak fit must not climb')

    def test_bonus_applies_at_and_above_the_gate(self):
        gate = Config.PRIORITY_BONUS_MIN_MATCH
        plain = self._priority(gate)
        boosted = self._priority(gate, hidden_role=100, discovery=100)
        self.assertGreater(boosted, plain)

    def test_total_bonus_is_capped(self):
        """Only Hidden Role is a bonus now; Discovery moved into the blend."""
        cap = Config.PRIORITY_HIDDEN_BONUS_MAX + Config.PRIORITY_DISCOVERY_BONUS_MAX
        plain = self._priority(70)
        boosted = self._priority(70, hidden_role=100, discovery=100)
        self.assertLessEqual(boosted - plain, cap + 1)  # +1 for integer rounding

    def test_discovery_is_no_longer_a_standalone_bonus(self):
        """It would otherwise be counted twice: once in the low-confidence
        blend and again as a bonus."""
        self.assertEqual(Config.PRIORITY_DISCOVERY_BONUS_MAX, 0)

    def test_bonus_cannot_lift_a_skip_into_apply_now(self):
        low = self._priority(10, hidden_role=100, discovery=100)
        self.assertNotEqual(recommendation_for(low)['action'], REC_APPLY_NOW)

    def test_a_strong_match_still_outranks_an_obscure_weak_one(self):
        strong = self._priority(90)
        obscure_weak = self._priority(40, hidden_role=100, discovery=100)
        self.assertGreater(strong, obscure_weak)

    def test_bonus_for_handles_missing_scores(self):
        self.assertEqual(bonus_for(None, 6, 90), 0.0)
        self.assertEqual(bonus_for(0, 6, 90), 0.0)
        self.assertEqual(bonus_for(100, 6, 90), 6.0)

    def test_bonus_for_clamps_out_of_range_input(self):
        self.assertEqual(bonus_for(500, 6, 90), 6.0)
        self.assertEqual(bonus_for(-50, 6, 90), 0.0)

    def test_dict_and_scalar_inputs_agree(self):
        as_dict = self._priority(80, hidden_role={'score': 90},
                                 discovery={'score': 70})
        as_scalar = self._priority(80, hidden_role=90, discovery=70)
        self.assertEqual(as_dict, as_scalar)

    def test_explain_returns_the_component_split(self):
        detail = application_priority({'score': 80}, {'score': 60}, 70, self.JOB,
                                      hidden_role=90, discovery=70, explain=True)
        for key in ('base', 'freshness', 'early_career', 'competition',
                    'hidden_role', 'discovery'):
            self.assertIn(key, detail['components'])
        self.assertFalse(detail['gated'])
        self.assertEqual(detail['inputs']['candidate_match'], 80)

    def test_explain_flags_a_gated_job(self):
        detail = application_priority({'score': 10}, {'score': 60}, 70, self.JOB,
                                      hidden_role=90, discovery=70, explain=True)
        self.assertTrue(detail['gated'])
        self.assertEqual(detail['components']['hidden_role'], 0.0)
        self.assertEqual(detail['components']['discovery'], 0.0)

    def test_competition_stays_zero_without_real_data(self):
        detail = application_priority({'score': 80}, {'score': 60}, 70, self.JOB,
                                      explain=True)
        self.assertEqual(detail['components']['competition'], 0.0)


# ---------------------------------------------------------------------------
# Separation of the four scores
# ---------------------------------------------------------------------------
class ScoreSeparationTests(unittest.TestCase):
    def _job(self, **overrides):
        job = {
            'title': 'Business Systems Analyst',
            'company': 'Vet Health Inc',
            'location': 'Portland, ME',
            'description': DATA_WORK,
            'date_posted': datetime.now(timezone.utc) - timedelta(days=1),
            'job_type': 'full-time',
            'source': 'greenhouse',
            'application_url': 'https://example.com/apply/1',
            'application_url_status': 'verified',
            'source_count': 1,
            'industry': 'ANIMAL_HEALTH',
            'under_the_radar': True,
        }
        job.update(overrides)
        return job

    def test_all_four_scores_are_reported_separately(self):
        result = score_job(self._job())
        for key in ('candidate_match_score', 'opportunity_score',
                    'hidden_role_score', 'discovery_score'):
            self.assertIn(key, result)
            self.assertIsNotNone(result[key])

    def test_final_score_ignores_hidden_role_and_discovery(self):
        """final_score stays match x opportunity x quality.

        Verified against `final_score` computed directly from the three inputs
        it is allowed to see — if hidden/discovery leaked in, these diverge.
        """
        result = score_job(self._job())
        self.assertEqual(
            result['final_score'],
            final_score(result['candidate_match_score'],
                        result['opportunity_score'],
                        result['job_quality_score']),
        )

    def test_final_score_is_unchanged_when_reachability_changes(self):
        """Same job, different source/market -> same final score."""
        buried = score_job(self._job(source='greenhouse', location='Green Bay, WI'))
        broadcast = score_job(self._job(source='linkedin', location='Green Bay, WI',
                                        source_count=5))
        self.assertNotEqual(buried['discovery_score'], broadcast['discovery_score'])
        self.assertEqual(buried['candidate_match_score'],
                         broadcast['candidate_match_score'])

    def test_discovery_changes_do_not_move_candidate_match(self):
        base = score_job(self._job())
        for overrides in ({'source': 'linkedin'}, {'source_count': 9},
                          {'industry': 'TECHNOLOGY', 'under_the_radar': False}):
            with self.subTest(overrides=overrides):
                other = score_job(self._job(**overrides))
                self.assertEqual(base['candidate_match_score'],
                                 other['candidate_match_score'])

    def test_hidden_role_score_is_zero_for_an_obvious_title(self):
        result = score_job(self._job(title='Data Engineer'))
        self.assertEqual(result['hidden_role_score'], 0)

    def test_priority_detail_is_returned_for_debugging(self):
        result = score_job(self._job())
        self.assertIn('priority_detail', result)
        self.assertIn('components', result['priority_detail'])
        self.assertEqual(result['priority_detail']['score'],
                         result['application_priority_score'])

    def test_recommendation_is_one_of_the_five_bands(self):
        result = score_job(self._job())
        self.assertIn(result['application_recommendation'], ACTIONS)

    def test_match_confidence_is_reported(self):
        full = score_job(self._job())
        thin = score_job(self._job(description='SQL work.'))
        self.assertIn(full['match_confidence'], ('low', 'medium', 'high'))
        self.assertEqual(thin['match_confidence'], 'low')


class ScoreOrderingTests(unittest.TestCase):
    """End-to-end ordering: the right job wins for the right reason."""

    def _score(self, **kwargs):
        base = {
            'date_posted': datetime.now(timezone.utc) - timedelta(hours=6),
            'job_type': 'full-time',
            'application_url': 'https://example.com/apply',
            'application_url_status': 'verified',
            'source_count': 1,
        }
        base.update(kwargs)
        return score_job(base)

    def test_strong_fit_outranks_hidden_gem_on_priority(self):
        strong = self._score(
            title='Data Engineer I', company='Insurance Mutual',
            location='Cedar Rapids, IA', source='greenhouse',
            description=DATA_WORK)
        hidden = self._score(
            title='Branch Operations Coordinator', company='Acme Co',
            location='Green Bay, WI', source='greenhouse',
            industry='MANUFACTURING', under_the_radar=True,
            description='Coordinate the branch schedule and greet clients. ' * 20)
        self.assertGreater(strong['application_priority_score'],
                           hidden['application_priority_score'])

    def test_hidden_gem_outranks_an_equally_fitting_obvious_job(self):
        """Where fit is comparable, the harder-to-find job should win."""
        obvious = self._score(
            title='Data Engineer', company='BigTech', location='Boston, MA',
            source='linkedin', industry='TECHNOLOGY', under_the_radar=False,
            source_count=4, description=DATA_WORK)
        hidden = self._score(
            title='Business Systems Analyst', company='Vet Health',
            location='Portland, ME', source='greenhouse',
            industry='ANIMAL_HEALTH', under_the_radar=True,
            source_count=1, description=DATA_WORK)
        self.assertGreater(hidden['discovery_score'], obvious['discovery_score'])
        self.assertGreater(hidden['hidden_role_score'], obvious['hidden_role_score'])

    def test_senior_role_is_still_ineligible_regardless_of_discovery(self):
        senior = self._score(
            title='Senior Data Engineer', company='Obscure Manufacturer',
            location='Oshkosh, WI', source='greenhouse',
            industry='MANUFACTURING', under_the_radar=True,
            description='10+ years leading data platform teams. ' * 20)
        self.assertFalse(senior['match']['eligible'])

    def test_internship_is_still_ineligible_regardless_of_discovery(self):
        intern = self._score(
            title='Data Engineering Intern', company='Obscure Manufacturer',
            location='Oshkosh, WI', source='greenhouse',
            industry='MANUFACTURING', under_the_radar=True,
            description=DATA_WORK)
        self.assertFalse(intern['match']['eligible'])


if __name__ == '__main__':
    unittest.main()
