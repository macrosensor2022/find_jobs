"""The seven V2 career families (§3, §4, §5).

The product was a single-lane Data Engineering filter. `Config.ROLE_AVOID`
contained the literal string 'software engineer', `role_classifier._ROLE_ANCHORS`
was data-only, and `briefing.realistic_filters` required a non-NULL
`role_tier` — so Software Engineering, Cloud/Infrastructure and generic
analyst titles were dropped before storage or invisible after it. Measured on
the live engine, the `ats` source rejected 133 of 190 discovered postings per
run as ineligible for this reason.

These tests pin the widened taxonomy and the three properties that make it
safe: every family classifies, off-target roles are still rejected, and
seniority is treated as a level problem rather than a role problem.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import careers  # noqa: E402
from config.settings import Config  # noqa: E402
from services.role_classifier import classify_role  # noqa: E402
from services.role_family import (  # noqa: E402
    HIDDEN_MIN_SIGNALS, LEGACY_FAMILY_ALIASES, canonical_family,
    classify_family, expand_family_values, label_for,
)


class TaxonomyShapeTests(unittest.TestCase):
    def test_seven_families(self):
        self.assertEqual(len(careers.families()), 7)

    def test_every_v2_family_is_present(self):
        expected = {
            'SOFTWARE_ENGINEERING', 'AI_ENGINEERING', 'MACHINE_LEARNING',
            'DATA_ENGINEERING', 'DATABASE_DATA_PLATFORM', 'ANALYTICS_BI',
            'CLOUD_INFRASTRUCTURE',
        }
        self.assertEqual(set(careers.families()), expected)

    def test_ai_and_ml_are_separate_families(self):
        """They were collapsed into one `AI_DATA` family before V2."""
        self.assertNotEqual(
            careers.label_for('AI_ENGINEERING'),
            careers.label_for('MACHINE_LEARNING'),
        )

    def test_every_family_has_titles_signals_and_queries(self):
        for family in careers.families():
            with self.subTest(family=family):
                self.assertTrue(careers.titles_for(family))
                self.assertTrue(careers.signals_for(family))
                self.assertTrue(careers.CAREER_FAMILIES[family]['query_variants'])
                self.assertIn(careers.fit_priority(family), (1, 2))

    def test_every_family_title_lands_in_a_tier(self):
        """A NULL `role_tier` is filtered out of every view, so no target
        family title may produce one."""
        tiered = {p for phrases in careers.role_tiers().values() for p in phrases}
        for family in careers.families():
            for title in careers.titles_for(family):
                with self.subTest(title=title):
                    self.assertIn(title, tiered)

    def test_title_phrases_are_matched_longest_first(self):
        """Otherwise 'software engineer' wins over 'backend software engineer'
        and the more specific family is lost."""
        lengths = [len(phrase) for phrase, _ in careers.all_titles()]
        self.assertEqual(lengths, sorted(lengths, reverse=True))

    def test_no_target_family_title_is_on_the_off_target_list(self):
        """The defect this taxonomy fixes, asserted directly."""
        off_target = {t.strip().lower() for t in careers.OFF_TARGET_TITLES}
        for family in careers.families():
            for title in careers.titles_for(family):
                with self.subTest(title=title):
                    self.assertNotIn(title, off_target)

    def test_anchor_tokens_cover_every_family(self):
        anchors = careers.anchor_tokens()
        for token in ('software', 'cloud', 'devops', 'ai', 'ml', 'data',
                      'database', 'sql', 'infrastructure', 'analytics'):
            with self.subTest(token=token):
                self.assertIn(token, anchors)


class EligibilityTests(unittest.TestCase):
    """Which titles the classifier admits, and which it still turns away."""

    TARGETS = [
        'Software Engineer', 'Software Engineer I', 'Software Developer',
        'Backend Software Engineer', 'Full Stack Engineer',
        'AI Engineer', 'Applied AI Engineer', 'LLM Engineer',
        'Machine Learning Engineer', 'NLP Engineer',
        'Data Engineer', 'ETL Developer', 'Analytics Engineer',
        'Database Developer', 'SQL Developer', 'Junior Database Administrator',
        'Business Intelligence Analyst', 'Business Systems Analyst',
        'Data Quality Analyst', 'Reporting Analyst',
        'Cloud Engineer', 'DevOps Engineer', 'Platform Engineer',
        'Site Reliability Engineer', 'Infrastructure Engineer',
    ]

    OFF_TARGET = [
        'Frontend Engineer', 'React Developer', 'UX Designer',
        'iOS Developer', 'Game Developer', 'Salesforce Developer',
        'Sales Engineer', 'Growth Engineer', 'Mechanical Engineer',
        'Civil Engineer', 'QA Engineer',
    ]

    def test_every_target_title_is_eligible_and_tiered(self):
        for title in self.TARGETS:
            with self.subTest(title=title):
                result = classify_role(title)
                self.assertFalse(result['avoid'], title)
                self.assertIsNotNone(result['tier'], title)

    def test_off_target_titles_are_still_rejected(self):
        for title in self.OFF_TARGET:
            with self.subTest(title=title):
                result = classify_role(title)
                self.assertTrue(result['avoid'], title)
                self.assertTrue(result['reasons'], title)

    def test_seniority_is_a_level_not_an_avoid(self):
        """A senior posting keeps its family so the UI can say 'wrong level'."""
        for title in ('Senior Software Engineer', 'Staff Data Engineer',
                      'Principal Cloud Engineer', 'Lead ML Engineer'):
            with self.subTest(title=title):
                result = classify_role(title)
                self.assertEqual(result['seniority'], 'senior', title)
                self.assertFalse(result['avoid'], title)

    def test_early_career_titles_detected(self):
        for title in ('New Grad Software Engineer', 'Junior Data Engineer',
                      'Associate Software Engineer', 'Data Engineer I'):
            with self.subTest(title=title):
                self.assertEqual(classify_role(title)['seniority'], 'entry')

    def test_internship_titles_detected_as_intern(self):
        for title in ('Software Engineering Intern', 'Data Engineer Co-op'):
            with self.subTest(title=title):
                self.assertEqual(classify_role(title)['seniority'], 'intern')


class FamilyClassificationTests(unittest.TestCase):
    def test_title_drives_the_primary_family(self):
        result = classify_family('Data Engineer', 'ETL with SQL and dbt')
        self.assertEqual(result['family'], 'DATA_ENGINEERING')
        self.assertEqual(result['method'], 'title')

    def test_specific_title_beats_general_one(self):
        result = classify_family('Machine Learning Engineer', 'model training')
        self.assertEqual(result['family'], 'MACHINE_LEARNING')

    def test_secondary_family_from_the_description(self):
        """§4: "Software Engineer — AI Platform" is genuinely both."""
        result = classify_family(
            'Software Engineer, AI Platform',
            'Build services in Python. Work with LLMs, RAG pipelines, '
            'embeddings and a vector database for semantic search.',
        )
        self.assertEqual(result['family'], 'SOFTWARE_ENGINEERING')
        self.assertEqual(result['secondary'], 'AI_ENGINEERING')
        self.assertIn('AI_ENGINEERING', result['families'])

    def test_generic_title_classified_from_responsibilities(self):
        """§4: classification must use the description, not only the title."""
        result = classify_family(
            'Technology Analyst',
            'Own ETL jobs and the data warehouse. Build data pipelines, '
            'maintain SSIS packages and dimensional models.',
        )
        self.assertEqual(result['family'], 'DATA_ENGINEERING')
        self.assertEqual(result['method'], 'description')

    def test_unclassifiable_posting_is_other_not_a_guess(self):
        result = classify_family('Regional Manager', 'Lead the branch team.')
        self.assertEqual(result['family'], 'OTHER')
        self.assertTrue(result['reasons'])

    def test_secondary_needs_real_evidence(self):
        """One incidental keyword must not earn a secondary family."""
        result = classify_family(
            'Data Engineer',
            'Build ETL pipelines and data warehouse models. Deployed on aws.',
        )
        self.assertNotEqual(result['secondary'], 'CLOUD_INFRASTRUCTURE')

    def test_qa_only_automation_is_excluded(self):
        result = classify_family(
            'Automation Engineer',
            'Write Selenium test cases and maintain the regression testing '
            'suite. Manual test execution and test plans.',
        )
        self.assertEqual(result['family'], 'OTHER')

    def test_every_family_is_reachable_from_a_realistic_posting(self):
        cases = {
            'SOFTWARE_ENGINEERING': ('Software Engineer I',
                                     'Python and Java REST APIs, microservices'),
            'AI_ENGINEERING': ('AI Engineer',
                               'LLM and RAG apps with embeddings'),
            'MACHINE_LEARNING': ('Machine Learning Engineer',
                                 'model training with pytorch'),
            'DATA_ENGINEERING': ('Data Engineer',
                                 'ETL and data warehouse pipelines'),
            'DATABASE_DATA_PLATFORM': ('Database Developer',
                                       'sql server stored procedures, t-sql'),
            'ANALYTICS_BI': ('Business Intelligence Analyst',
                             'power bi dashboards and reporting'),
            'CLOUD_INFRASTRUCTURE': ('Cloud Engineer',
                                     'aws terraform and kubernetes'),
        }
        for family, (title, desc) in cases.items():
            with self.subTest(family=family):
                self.assertEqual(classify_family(title, desc)['family'], family)


class HiddenRoleTests(unittest.TestCase):
    """§5 — the roles a normal title-based search would miss."""

    def test_business_systems_analyst_is_a_hidden_role(self):
        result = classify_family(
            'Business Systems Analyst',
            'Write SQL queries, maintain ETL jobs and data integration '
            'between systems, build Power BI reports and monitor data '
            'quality for the manufacturing group.',
        )
        self.assertTrue(result['hidden_fit'])
        self.assertTrue(result['hidden_fit_reason'])

    def test_hidden_role_reason_names_the_actual_overlap(self):
        """§5: the system must show *why*, not just assert 'hidden'."""
        result = classify_family(
            'Operations Analyst',
            'Build SQL reports, manage ETL feeds and Power BI dashboards.',
        )
        self.assertTrue(result['hidden_fit'])
        reason = result['hidden_fit_reason']
        self.assertTrue(any(sig in reason for sig in result['hidden_signals']))

    def test_obvious_titles_are_not_hidden_roles(self):
        for title in ('Data Engineer', 'Software Engineer', 'AI Engineer',
                      'Data Analyst', 'Cloud Engineer', 'Database Developer'):
            with self.subTest(title=title):
                result = classify_family(
                    title, 'SQL, ETL, python, power bi, aws, data pipelines',
                )
                self.assertFalse(
                    result['hidden_fit'],
                    f'{title} is exactly what a normal search finds',
                )

    def test_a_single_signal_is_not_enough(self):
        result = classify_family('Office Coordinator',
                                 'Some reporting in excel.')
        self.assertFalse(result['hidden_fit'])

    def test_threshold_is_two_signals(self):
        self.assertEqual(HIDDEN_MIN_SIGNALS, 2)


class LegacyFamilyTests(unittest.TestCase):
    """~366 stored rows carry pre-V2 family values; they must stay readable."""

    def test_legacy_values_resolve_to_current_families(self):
        for legacy, current in LEGACY_FAMILY_ALIASES.items():
            with self.subTest(legacy=legacy):
                self.assertEqual(canonical_family(legacy), current)
                self.assertIn(current, careers.families())

    def test_every_stored_legacy_value_has_a_label(self):
        for legacy in ('AI_DATA', 'DATABASE_SQL', 'CLOUD_DATA',
                       'DATA_AUTOMATION', 'DATA_QUALITY',
                       'DATA_ENGINEERING', 'ANALYTICS_BI'):
            with self.subTest(legacy=legacy):
                self.assertTrue(label_for(legacy))
                self.assertNotEqual(label_for(legacy), legacy)

    def test_family_filter_includes_legacy_values(self):
        """A SQL filter on the current key alone would hide every legacy row."""
        values = expand_family_values(['MACHINE_LEARNING'])
        self.assertIn('MACHINE_LEARNING', values)
        self.assertIn('AI_DATA', values)

    def test_no_selection_means_no_filter(self):
        self.assertIsNone(expand_family_values(None))
        self.assertIsNone(expand_family_values([]))

    def test_unknown_family_is_passed_through_not_dropped(self):
        self.assertEqual(canonical_family('SOMETHING_NEW'), 'SOMETHING_NEW')


class QueryVariantTests(unittest.TestCase):
    """§21 — do not rely on exact title search."""

    def test_each_family_has_several_variants(self):
        for family, variants in careers.query_variants().items():
            with self.subTest(family=family):
                self.assertGreaterEqual(len(variants), 5)

    def test_flat_list_is_deduplicated(self):
        flat = careers.all_query_variants()
        self.assertEqual(len(flat), len(set(flat)))

    def test_selection_narrows_the_variants(self):
        only_de = careers.all_query_variants(['DATA_ENGINEERING'])
        self.assertIn('ETL Developer', only_de)
        self.assertNotIn('Cloud Engineer', only_de)

    def test_config_exposes_the_families_for_user_selection(self):
        self.assertEqual(len(Config.ENABLED_CAREER_FAMILIES), 7)
        for family in Config.ENABLED_CAREER_FAMILIES:
            self.assertIn(family, Config.CAREER_FAMILY_LABELS)


if __name__ == '__main__':
    unittest.main()
