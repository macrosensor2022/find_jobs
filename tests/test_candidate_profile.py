"""The candidate profile stated by the user on 2026-10-27.

These pin facts and boundaries, not numbers: what the profile may claim,
which skills are evidenced where, and how start timing is judged.
"""

import os
import sys
import unittest
from datetime import date

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import Config  # noqa: E402
from services import eligibility  # noqa: E402


class ProfileFactsTests(unittest.TestCase):
    def test_graduation_and_earliest_start(self):
        self.assertEqual(Config.grad_date(), date(2027, 5, 15))
        self.assertEqual(eligibility.earliest_start_date(), date(2027, 6, 1))

    def test_work_authorization_is_f1_not_citizen(self):
        auth = Config.WORK_AUTHORIZATION
        self.assertEqual(auth['status'], 'F-1')
        self.assertFalse(auth['is_us_citizen'])
        self.assertFalse(auth['is_permanent_resident'])
        self.assertFalse(auth['has_permanent_authorization'])
        self.assertTrue(auth['needs_future_sponsorship'])

    def test_unconfirmed_tools_are_not_claimed(self):
        claimed = {name.lower() for name, _, _ in Config.PROFILE_SKILLS}
        for tool in Config.NOT_CLAIMED_SKILLS + ['Azure', 'Hadoop', 'PyTorch']:
            with self.subTest(tool=tool):
                self.assertNotIn(tool.lower(), claimed)

    def test_only_named_production_tools_are_proficiency_five(self):
        top = {name for name, _, prof in Config.PROFILE_SKILLS if prof == 5}
        self.assertEqual(top, {'SQL', 'T-SQL', 'SQL Server', 'SSIS', 'Python'})

    def test_skill_evidence_is_backed_by_an_entry(self):
        used = {s for e in Config.EXPERIENCE for s in e['skills_used']}
        built = {s for p in Config.PROJECTS for s in p['tech_stack']}
        for name, level in Config.PROFILE_SKILL_EVIDENCE.items():
            with self.subTest(skill=name):
                self.assertIn(name, used if level == 'professional' else built)

    def test_projects_are_separate_from_experience_and_completed(self):
        companies = {e['company'] for e in Config.EXPERIENCE}
        for project in Config.PROJECTS:
            self.assertEqual(project['status'], 'completed')
            self.assertNotIn(project['name'], companies)

    def test_besant_claims_no_numeric_improvement(self):
        besant = next(e for e in Config.EXPERIENCE if e['company'] == 'Besant Technologies')
        self.assertNotRegex(besant['description'], r'\d+\s*%')


class StartTimingTests(unittest.TestCase):
    def test_start_before_earliest_start_fails(self):
        check = eligibility.assess_timing('Start date: May 2027.')
        self.assertEqual(check['status'], eligibility.FAIL)
        self.assertIn('earliest June 2027 start', check['reason'])

    def test_june_2027_start_is_ok(self):
        check = eligibility.assess_timing('Start date: June 2027.')
        self.assertEqual(check['status'], eligibility.OK)

    def test_graduation_window_still_uses_graduation(self):
        check = eligibility.assess_timing('Open to students graduating in May 2027.')
        self.assertEqual(check['status'], eligibility.OK)


class LocationStrategyTests(unittest.TestCase):
    def test_priority_markets_preferred_and_hubs_not_excluded(self):
        # Restated 2026-11-30: ten priority markets (AR added); home (ME)
        # acceptable.
        self.assertEqual(Config.PREFERRED_STATES,
                         ['NC', 'OH', 'MN', 'WI', 'PA', 'IN', 'MO', 'GA', 'MI', 'AR'])
        self.assertIn('ME', Config.ACCEPTABLE_STATES)
        for hub in ('NY', 'MA', 'CA', 'WA', 'TX', 'IL'):
            self.assertNotIn(hub, Config.EXCLUDED_STATES)


if __name__ == '__main__':
    unittest.main()
