"""Regression tests for the two Phase 4 corrections.

**Correction 1 — the confidence clamp is symmetric.**
It originally guarded only `LOW PRIORITY` / `SKIP`. But a provisional posting
can reach `APPLY NOW` numerically on freshness and opportunity alone, having
never had its requirements, skills or seniority checked — two such jobs were
sitting in `HIGH PRIORITY` on the live pool. Recommending an application on no
evidence of fit is the same unsupported claim in the other direction, so the
band is now held at `REVIEW` both ways. The numeric priority score is
untouched and still orders the list.

**Correction 2 — token/phrase-aware signal matching.**
`role_family._signal_hits` used plain `s in text`, so short signals matched
inside unrelated words: `ssis` in "a**ssis**tant", `aws` in "l**aws**", `rag`
in "ave**rag**e", `git` in "di**git**al". 621 of 809 stored jobs carried at
least one bogus signal and 183 had the wrong primary career family — a "Human
Resources Coordinator" classified as AI Engineering. The repo already had the
right helper (`text_utils.word_present`) and already pinned this bug class for
the skills extractor; the family classifier simply bypassed both.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import careers  # noqa: E402
from config.settings import Config  # noqa: E402
from services.priority import (  # noqa: E402
    ACTIONS, REC_APPLY_NOW, REC_HIGH_PRIORITY, REC_LOW_PRIORITY, REC_REVIEW,
    REC_SKIP, clamped_band, recommendation_for,
)
from services.ranking import score_job  # noqa: E402
from services.role_family import (  # noqa: E402
    _signal_hits, _title_family, classify_family, is_data_automation,
)
from services.text_utils import word_present  # noqa: E402


def _now():
    return datetime.now(timezone.utc)


DATA_WORK = (
    'You will write SQL queries, maintain ETL jobs and data integration '
    'between systems, build Power BI dashboards, and monitor data quality. '
    'Experience with a data warehouse, data modeling and SSIS packages '
    'is helpful. Python is a plus. '
) * 3


#: The statements the eligibility gate needs before a job is application-ready.
ELIGIBLE = ('This is a full-time position. Visa sponsorship is available. '
            'OPT candidates are welcome. We participate in E-Verify and will '
            'complete Form I-983 for STEM OPT. '
            'Open to candidates graduating in May 2027. ')


# ===========================================================================
# Correction 1 — symmetric confidence clamp
# ===========================================================================
class ProvisionalCannotExceedReviewTests(unittest.TestCase):
    """A provisional job never renders as APPLY NOW or HIGH PRIORITY."""

    def test_no_score_promotes_a_provisional_job_above_review(self):
        for score in range(0, 101):
            with self.subTest(score=score):
                action = recommendation_for(score, confident=False)['action']
                self.assertEqual(action, REC_REVIEW)

    def test_provisional_pool_uses_exactly_one_band(self):
        seen = {recommendation_for(s, confident=False)['action']
                for s in range(0, 101)}
        self.assertEqual(seen, {REC_REVIEW})

    def test_perfect_freshness_and_opportunity_cannot_promote(self):
        """The exact case that motivated this: fresh + attractive + no text."""
        result = score_job({
            'title': 'Data Engineer I',
            'company': 'Acme Manufacturing',
            'location': 'Green Bay, WI',
            'description': '',                       # nothing to assess
            'date_posted': _now() - timedelta(minutes=30),   # maximally fresh
            'job_type': 'full-time',
            'source': 'greenhouse',                  # most direct source
            'application_url': 'https://example.com/apply',
            'application_url_status': 'verified',    # best accessibility
            'source_count': 1,
            'industry': 'MANUFACTURING',
            'under_the_radar': True,
        })
        self.assertFalse(result['priority_detail']['confident'])
        self.assertEqual(result['application_recommendation'], REC_REVIEW)

    def test_the_numeric_score_is_retained_not_flattened(self):
        """Ordering must survive the clamp — only the label is withheld."""
        base = {
            'title': 'Data Engineer I', 'company': 'Acme',
            'location': 'Green Bay, WI', 'description': '',
            'job_type': 'full-time', 'source': 'greenhouse',
            'application_url': 'https://example.com/a',
            'application_url_status': 'verified', 'source_count': 1,
        }
        fresh = score_job(dict(base, date_posted=_now() - timedelta(hours=1)))
        stale = score_job(dict(base, date_posted=_now() - timedelta(days=25)))
        self.assertEqual(fresh['application_recommendation'], REC_REVIEW)
        self.assertEqual(stale['application_recommendation'], REC_REVIEW)
        self.assertGreater(fresh['application_priority_score'],
                           stale['application_priority_score'])

    def test_clamp_is_reported_so_the_ui_can_explain_it(self):
        result = score_job({
            'title': 'Data Engineer I', 'company': 'Acme',
            'location': 'Green Bay, WI', 'description': '',
            'date_posted': _now() - timedelta(minutes=10),
            'job_type': 'full-time', 'source': 'greenhouse',
            'application_url': 'https://example.com/a',
            'application_url_status': 'verified', 'source_count': 1,
        })
        detail = result['priority_detail']
        if detail['score'] >= Config.PRIORITY_BAND_HIGH:
            self.assertTrue(detail['band_clamped'])

    def test_clamped_band_helper_flags_both_directions(self):
        high = Config.PRIORITY_BAND_APPLY_NOW + 5
        low = Config.PRIORITY_BAND_LOW - 5
        mid = Config.PRIORITY_BAND_REVIEW + 1
        self.assertEqual(clamped_band(high, confident=False), (REC_REVIEW, True))
        self.assertEqual(clamped_band(low, confident=False), (REC_REVIEW, True))
        self.assertEqual(clamped_band(mid, confident=False), (REC_REVIEW, False))

    def test_clamp_reason_says_why_it_was_held(self):
        promoted = recommendation_for(95, confident=False)
        demoted = recommendation_for(5, confident=False)
        self.assertIn('review', promoted['reason'].lower())
        self.assertNotEqual(promoted['reason'], demoted['reason'],
                            'the two directions need distinct explanations')


class AssessedJobsReachEveryBandTests(unittest.TestCase):
    """The clamp must not make the other four bands dead config."""

    def test_all_five_bands_reachable_for_an_assessed_job(self):
        seen = {recommendation_for(s, confident=True)['action']
                for s in range(0, 101)}
        self.assertEqual(seen, set(ACTIONS))

    def test_each_band_at_its_threshold(self):
        cases = [
            (Config.PRIORITY_BAND_APPLY_NOW, REC_APPLY_NOW),
            (Config.PRIORITY_BAND_HIGH, REC_HIGH_PRIORITY),
            (Config.PRIORITY_BAND_REVIEW, REC_REVIEW),
            (Config.PRIORITY_BAND_LOW, REC_LOW_PRIORITY),
            (Config.PRIORITY_BAND_LOW - 1, REC_SKIP),
        ]
        for score, expected in cases:
            with self.subTest(score=score):
                self.assertEqual(
                    recommendation_for(score, confident=True)['action'],
                    expected)

    def test_a_well_described_strong_job_still_reaches_apply_now(self):
        # The eligibility gate needs every hard check positively satisfied:
        # sponsorship, graduation window and full-time stated in the posting.
        result = score_job({
            'title': 'Data Engineer I',
            'company': 'Insurance Mutual',
            'location': 'Cedar Rapids, IA',
            'description': DATA_WORK + ELIGIBLE,
            'last_verified_at': _now(),
            'date_posted': _now() - timedelta(hours=3),
            'job_type': 'full-time', 'source': 'greenhouse',
            'application_url': 'https://example.com/apply',
            'application_url_status': 'verified', 'source_count': 1,
        })
        self.assertTrue(result['priority_detail']['confident'])
        self.assertIn(result['application_recommendation'],
                      (REC_APPLY_NOW, REC_HIGH_PRIORITY))

    def test_default_caller_is_unaffected(self):
        """`confident` omitted must behave exactly as before the clamp."""
        for score in (95, 70, 60, 50, 10):
            with self.subTest(score=score):
                self.assertEqual(recommendation_for(score)['action'],
                                 recommendation_for(score, confident=None)['action'])
        self.assertEqual(recommendation_for(95)['action'], REC_APPLY_NOW)
        self.assertEqual(recommendation_for(10)['action'], REC_SKIP)


# ===========================================================================
# Correction 2 — token/phrase-aware matching
# ===========================================================================
class SubstringFalsePositiveTests(unittest.TestCase):
    """The measured false positives, asserted individually."""

    #: (signal, text that contains it only as a substring)
    CASES = [
        ('ssis', 'The assistant will assist with onboarding'),
        ('ssis', 'Assisting the team and assisted living support'),
        ('aws', 'Comply with all applicable laws and regulations'),
        ('aws', 'The company draws on decades of experience'),
        ('rag', 'Above average performance across storage systems'),
        ('rag', 'We leverage fragmented data and encourage growth'),
        ('git', 'Digital records and legitimate business needs'),
        ('git', 'Mitigate risk across the organisation'),
        ('sql', 'No such acronym appears here'),
        ('elt', 'Health and welterweight categories'),
        ('dbt', 'No debt collection duties'),
        ('nlp', 'A random string: xnlpy'),
    ]

    def test_word_present_rejects_each_substring(self):
        for signal, text in self.CASES:
            with self.subTest(signal=signal, text=text[:30]):
                self.assertFalse(word_present(signal, text.lower()),
                                 f'{signal!r} must not match {text!r}')

    def test_signal_scan_rejects_each_substring(self):
        for signal, text in self.CASES:
            with self.subTest(signal=signal, text=text[:30]):
                hits = _signal_hits(text.lower())
                flat = [s for group in hits.values() for s in group]
                self.assertNotIn(signal, flat)

    def test_hr_coordinator_is_no_longer_an_ai_engineering_role(self):
        """The live example: 'assist' + 'laws' + 'average' -> AI_ENGINEERING."""
        description = (
            'The Human Resources Coordinator will assist the HR team, '
            'ensure compliance with employment laws, maintain digital '
            'records, and handle above average request volumes. '
        ) * 3
        result = classify_family('Human Resources Coordinator', description)
        self.assertNotIn(result['family'],
                         ('AI_ENGINEERING', 'MACHINE_LEARNING',
                          'DATA_ENGINEERING', 'SOFTWARE_ENGINEERING'))
        self.assertFalse(result['hidden_fit'])

    def test_cleaning_assistant_is_no_longer_data_engineering(self):
        description = ('Cleaning Assistant to assist with evening custodial '
                       'duties across the digital campus. ') * 4
        result = classify_family('Cleaning Assistant Afternoon Evening',
                                 description)
        self.assertNotEqual(result['family'], 'DATA_ENGINEERING')

    def test_short_title_phrases_do_not_match_inside_words(self):
        """'sde', 'sre', 'dba' are taxonomy titles short enough to hit."""
        for title in ('Insder Program Lead', 'Disregard This Role',
                      'Handbag Designer'):
            with self.subTest(title=title):
                family, phrase = _title_family(title.lower())
                self.assertIsNone(phrase, f'{title!r} matched {phrase!r}')


class LegitimateMatchTests(unittest.TestCase):
    """Everything that should match, still matches."""

    EXACT = [
        ('We use SSIS packages and SQL Server daily', 'ssis'),
        ('Deploy to AWS with Terraform', 'aws'),
        ('Build RAG pipelines over our documents', 'rag'),
        ('Version control with Git and code review', 'git'),
        ('Write SQL against the warehouse', 'sql'),
        ('Transform with dbt models', 'dbt'),
        ('ELT into Snowflake', 'elt'),
        ('NLP models for ticket triage', 'nlp'),
    ]

    PHRASES = [
        ('Build data pipelines end to end', 'data pipeline'),
        ('Maintain the data warehouse', 'data warehouse'),
        ('Reporting in Power BI', 'power bi'),
        ('Applied machine learning research', 'machine learning'),
        ('Own our CI/CD pipelines', 'ci/cd'),
        ('Work with large language model providers', 'large language model'),
        ('Retrieval augmented generation over docs', 'retrieval augmented'),
        ('Infrastructure as code with Terraform', 'infrastructure as code'),
    ]

    def test_single_token_signals_still_match(self):
        for text, signal in self.EXACT:
            with self.subTest(signal=signal):
                self.assertTrue(word_present(signal, text.lower()))
                hits = _signal_hits(text.lower())
                flat = [s for group in hits.values() for s in group]
                self.assertIn(signal, flat)

    def test_multi_word_phrases_still_match(self):
        for text, phrase in self.PHRASES:
            with self.subTest(phrase=phrase):
                self.assertTrue(word_present(phrase, text.lower()),
                                f'{phrase!r} missing from {text!r}')

    def test_separator_variants_of_a_phrase_match(self):
        for text in ('Power BI dashboards', 'Power-BI dashboards',
                     'Power_BI dashboards'):
            with self.subTest(text=text):
                self.assertTrue(word_present('power bi', text.lower()))

    def test_plural_forms_of_a_phrase_match(self):
        self.assertTrue(word_present('data pipeline', 'we own data pipelines'))
        self.assertTrue(word_present('stored procedure',
                                     'writes stored procedures'))

    def test_case_is_ignored(self):
        for text in ('SSIS packages', 'ssis packages', 'Ssis Packages'):
            with self.subTest(text=text):
                self.assertTrue(word_present('ssis', text.lower()))

    def test_every_configured_signal_matches_itself(self):
        """No signal may be made unmatchable by the boundary anchors."""
        for family in careers.families():
            for signal in careers.signals_for(family):
                with self.subTest(family=family, signal=signal):
                    self.assertTrue(
                        word_present(signal, f'we work with {signal} daily'),
                        f'{signal!r} cannot match its own text')

    def test_every_taxonomy_title_matches_itself(self):
        for phrase, family in careers.all_titles():
            with self.subTest(phrase=phrase):
                found_family, found = _title_family(phrase)
                self.assertIsNotNone(found, f'{phrase!r} no longer matches')


class TaxonomyBehaviourPreservedTests(unittest.TestCase):
    """Existing classification behaviour must be unchanged."""

    def test_each_family_still_reachable_from_a_realistic_posting(self):
        cases = {
            'SOFTWARE_ENGINEERING': ('Software Engineer I',
                                     'Python and Java REST apis, microservices, '
                                     'unit tests and code review. ' * 4),
            'AI_ENGINEERING': ('AI Engineer',
                               'LLM and generative ai apps using rag, '
                               'embeddings and a vector database. ' * 4),
            'MACHINE_LEARNING': ('Machine Learning Engineer',
                                 'Model training with pytorch, feature '
                                 'engineering and mlops. ' * 4),
            'DATA_ENGINEERING': ('Data Engineer',
                                 'ETL and data pipelines into the data '
                                 'warehouse using ssis and dbt. ' * 4),
            'DATABASE_DATA_PLATFORM': ('Database Developer',
                                       'T-SQL stored procedures, query '
                                       'optimization and indexing in '
                                       'sql server. ' * 4),
            'ANALYTICS_BI': ('Business Intelligence Analyst',
                             'Power BI dashboards with dax, kpi metrics and '
                             'data quality monitoring. ' * 4),
            'CLOUD_INFRASTRUCTURE': ('Cloud Engineer',
                                     'AWS with terraform, kubernetes, docker '
                                     'and ci/cd via jenkins. ' * 4),
        }
        for family, (title, desc) in cases.items():
            with self.subTest(family=family):
                self.assertEqual(classify_family(title, desc)['family'], family)

    def test_secondary_family_detection_still_works(self):
        result = classify_family(
            'Software Engineer, AI Platform',
            'Build services in Python with rest apis. Work with llm, rag '
            'pipelines, embeddings and a vector database for semantic '
            'search. ' * 3)
        self.assertEqual(result['family'], 'SOFTWARE_ENGINEERING')
        self.assertEqual(result['secondary'], 'AI_ENGINEERING')

    def test_description_fallback_still_works(self):
        result = classify_family(
            'Technology Analyst',
            'Own ETL jobs and the data warehouse, build data pipelines and '
            'maintain ssis packages with dimensional modeling. ' * 3)
        self.assertEqual(result['family'], 'DATA_ENGINEERING')
        self.assertEqual(result['method'], 'description')

    def test_qa_only_guard_still_excludes_test_automation(self):
        result = classify_family(
            'Automation Engineer',
            'Write selenium test cases, maintain the regression testing '
            'suite, run manual test passes and own test plans. ' * 3)
        self.assertEqual(result['family'], 'OTHER')

    def test_data_flavoured_automation_still_recognised(self):
        result = classify_family(
            'Automation Engineer',
            'Build Python and SQL workflows orchestrated with Azure '
            'Functions, plus data integration jobs. ' * 3)
        self.assertEqual(result['family'], 'DATA_ENGINEERING')
        self.assertTrue(is_data_automation(result['family'],
                                           'sql etl data pipeline orchestration'))

    def test_genuine_hidden_role_still_detected(self):
        result = classify_family('Business Systems Analyst', DATA_WORK)
        self.assertTrue(result['hidden_fit'])
        self.assertTrue(result['hidden_fit_reason'])

    def test_hidden_role_signals_are_all_substantive(self):
        result = classify_family('Operations Analyst', DATA_WORK)
        for signal in result['hidden_signals']:
            with self.subTest(signal=signal):
                self.assertFalse(careers.is_weak_signal(signal))
                self.assertTrue(word_present(signal, DATA_WORK.lower()),
                                f'{signal!r} reported but not actually present')

    def test_title_forms_exposed_by_the_fix_are_covered(self):
        """These reached a family only via the substring bug.

        The github_newgrad stub description contains "SimplifyJobs GitHub",
        and `'git' in text` matched it — so every such posting classified as
        Software Engineering. With that fixed, 20 legitimately-targetable
        postings had no matching title phrase, and the taxonomy gained four:
        'data science', 'data analytics', 'analytics engineering',
        'ai engineering'.
        """
        cases = {
            'Data Science Analyst': 'MACHINE_LEARNING',
            'Data Science Associate': 'MACHINE_LEARNING',
            'Data Analytics Engineering': 'DATA_ENGINEERING',
            'Data Analytics Associate': 'ANALYTICS_BI',
            'Data and AI Engineering New Grad': 'AI_ENGINEERING',
            'AI Engineering Intern': 'AI_ENGINEERING',
        }
        for title, expected in cases.items():
            with self.subTest(title=title):
                family, phrase = _title_family(title.lower())
                self.assertEqual(family, expected)
                self.assertIsNotNone(phrase)

    def test_non_technical_titles_still_match_nothing(self):
        """The bug had given career families to cleaners and accountants."""
        for title in ('General Cleaner Caribe Hilton', 'AP Accountant',
                      'Front Office Executive', 'Sales Assistant',
                      'Human Resources Coordinator'):
            with self.subTest(title=title):
                family, phrase = _title_family(title.lower())
                self.assertIsNone(phrase, f'{title!r} matched {phrase!r}')

    def test_a_cleaner_gets_no_career_family_from_a_stub_description(self):
        stub = ('Category: AI/ML/Data Source list: SimplifyJobs GitHub '
                'Sponsorship note: Other Degrees: PhD')
        for title in ('General Cleaner Caribe Hilton', 'AP Accountant',
                      'Front Office Executive'):
            with self.subTest(title=title):
                self.assertEqual(classify_family(title, stub)['family'], 'OTHER')

    def test_the_stub_description_no_longer_implies_software_engineering(self):
        """'SimplifyJobs GitHub' must not match the 'git' signal."""
        stub = 'Source list: SimplifyJobs GitHub'
        hits = _signal_hits(stub.lower())
        flat = [s for group in hits.values() for s in group]
        self.assertNotIn('git', flat)

    def test_reported_signals_are_genuinely_present(self):
        """No reported signal may be an artefact of loose matching."""
        for title, desc in (('Data Engineer', DATA_WORK),
                            ('Human Resources Coordinator',
                             'Assist the team, follow employment laws, keep '
                             'digital records. ' * 4)):
            result = classify_family(title, desc)
            haystack = f'{title}. {desc}'.lower()
            for family, signals in result['signals'].items():
                for signal in signals:
                    with self.subTest(title=title, signal=signal):
                        self.assertTrue(word_present(signal, haystack))


class StoredRecordSafetyTests(unittest.TestCase):
    """Neither correction may delete or needlessly rewrite stored data."""

    def test_corrections_add_no_destructive_database_operation(self):
        import inspect
        import services.priority as priority_mod
        import services.ranking as ranking_mod
        import services.role_family as family_mod
        for module in (priority_mod, ranking_mod, family_mod):
            source = inspect.getsource(module)
            with self.subTest(module=module.__name__):
                for banned in ('session.delete', '.drop(', 'DELETE FROM',
                               'TRUNCATE', 'session.execute'):
                    self.assertNotIn(banned, source)

    def test_scoring_is_pure_with_respect_to_its_input(self):
        """`score_job` must not mutate the job dict it was handed."""
        payload = {
            'title': 'Data Engineer I', 'company': 'Acme',
            'location': 'Green Bay, WI', 'description': DATA_WORK,
            'date_posted': _now() - timedelta(days=1),
            'job_type': 'full-time', 'source': 'greenhouse',
            'application_url': 'https://example.com/a',
            'application_url_status': 'verified', 'source_count': 1,
        }
        before = dict(payload)
        score_job(payload)
        self.assertEqual(payload, before)

    def test_rescore_only_touches_fields_the_engine_owns(self):
        """`needs_rescore` must not report a row that is already complete —
        otherwise every startup rewrites the whole table."""
        from services.rescore import needs_rescore

        class Row:
            final_score = 50.0
            application_recommendation = REC_REVIEW
            application_priority_score = 50
            golden_opportunity_score = 50.0
            industry = 'MANUFACTURING'
            hidden_role_score = 0
            discovery_score = 40
            priority_breakdown = '{}'
            match_confidence = 'low'
            match_measured_weight = 0.15
            role_tier = 1
            role_blocked = False

        self.assertFalse(needs_rescore(Row()))

    def test_legacy_band_values_still_resolve_without_a_rewrite(self):
        from services.priority import canonical_action
        self.assertEqual(canonical_action('APPLY'), REC_HIGH_PRIORITY)
        self.assertEqual(canonical_action('WATCH'), REC_REVIEW)


if __name__ == '__main__':
    unittest.main()
