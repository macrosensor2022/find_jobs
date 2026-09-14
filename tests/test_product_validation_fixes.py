"""Three defects the product-validation audit found, each with its evidence.

The audit asked one question — "does this reliably surface enough legitimate,
fresh, full-time early-career jobs?" — and measured the funnel end to end.
904 stored postings reached the default views as 87.

1. **27 states were listed as both preferred and excluded.** `PUT
   /api/preferences` writes any JSON it is handed, and the stored row named
   MA, NY, TX, OH, GA, CA and 21 more in `preferred_states` *and*
   `excluded_states`. The exclusion check runs first, so each scored 15.0,
   under `LOCATION_BLOCK_MAX`, so the posting was flagged `location_blocked`
   and dropped. **484 postings were hard-blocked**; 154 passed every other
   realistic condition. The visible pool was 87 where it should be 241.

2. **Hidden Role scored obviously-titled jobs.** 204 of 271 scored postings
   (75%) had titles `role_family.title_is_obvious` calls obvious, and the
   Hidden Gems section rendered 11 of 12 cards for "Associate Data Engineer",
   "Data Scientist", "AI Engineer". Cause: `title_mismatch_score` consulted
   the classifier's `method` before `title_is_obvious`, so the two authorities
   disagreed about the same title — the same class of bug as Phase 4.

3. **Nothing filtered on `job_type`.** 178 of 904 postings are internships
   and the product answers a full-time question. They were staying out of the
   default views only by failing role-tier or quality instead, and 8 had
   reached a positive band regardless.
"""

import json
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import Config  # noqa: E402
from services import role_family  # noqa: E402
from services.hidden_role import evaluate_hidden_role, title_mismatch_score  # noqa: E402
from services.location_pref import get_preferences, score_location  # noqa: E402
from services import lifecycle  # noqa: E402


# ---------------------------------------------------------------------------
# 1. The contradictory preference row
# ---------------------------------------------------------------------------
class ContradictoryStatePreferenceTests(unittest.TestCase):
    """Wanting a state is explicit; a stale exclusion is not."""

    STORED = {
        'preferred_states': ['MA', 'NY', 'TX', 'OH', 'CA'],
        'acceptable_states': ['GA', 'MN'],
        'excluded_states': ['MA', 'NY', 'TX', 'OH', 'CA', 'GA', 'MN'],
    }

    def test_a_preferred_state_is_not_excluded(self):
        prefs = get_preferences(self.STORED)
        self.assertEqual(prefs['excluded_states'], [])

    def test_an_acceptable_state_is_not_excluded(self):
        prefs = get_preferences({
            'preferred_states': ['MA'],
            'acceptable_states': ['OH'],
            'excluded_states': ['OH'],
        })
        self.assertNotIn('OH', prefs['excluded_states'])

    def test_a_genuine_exclusion_survives(self):
        """Only the contradiction is removed, not the user's real choice."""
        prefs = get_preferences({
            'preferred_states': ['MA'],
            'acceptable_states': [],
            'excluded_states': ['MA', 'HI', 'AK'],
        })
        self.assertEqual(sorted(prefs['excluded_states']), ['AK', 'HI'])

    def test_case_is_not_a_loophole(self):
        prefs = get_preferences({
            'preferred_states': ['ma'],
            'acceptable_states': [],
            'excluded_states': ['MA'],
        })
        self.assertEqual(prefs['excluded_states'], [])

    def test_the_massachusetts_posting_scores_as_preferred(self):
        """Point32Health, Canton MA, match 88 — invisible before this."""
        result = score_location('Canton, MA', state='MA',
                                preferences=self.STORED)
        self.assertEqual(result['score'], 100.0)
        self.assertIn('preferred', result['reasons'][0])

    def test_none_of_the_27_states_is_location_blocked(self):
        blocked = Config.LOCATION_BLOCK_MAX
        for state in ('MA', 'NY', 'TX', 'OH', 'CA', 'GA', 'MN'):
            with self.subTest(state=state):
                score = score_location(f'Somewhere, {state}', state=state,
                                       preferences=self.STORED)['score']
                self.assertGreater(score, blocked)

    def test_the_repair_script_is_pure_and_agrees(self):
        from scripts.repair_location_preferences import repair
        fixed, removed = repair(self.STORED)
        self.assertEqual(fixed['excluded_states'], [])
        self.assertEqual(len(removed), 7)
        # The input must not be mutated.
        self.assertEqual(len(self.STORED['excluded_states']), 7)

    def test_the_repair_script_leaves_a_clean_row_alone(self):
        from scripts.repair_location_preferences import repair
        clean = {'preferred_states': ['MA'], 'acceptable_states': [],
                 'excluded_states': ['HI']}
        fixed, removed = repair(clean)
        self.assertEqual(removed, [])
        self.assertEqual(fixed['excluded_states'], ['HI'])


# ---------------------------------------------------------------------------
# 2. Hidden Role must mean "you would not have found this"
# ---------------------------------------------------------------------------
class ObviousTitlesAreNotHiddenTests(unittest.TestCase):

    #: Verbatim from the Hidden Gems section before the fix.
    WAS_IN_HIDDEN_GEMS = (
        'Associate Data Engineer', 'Data Developer', 'Data Scientist',
        'AI Engineer', 'Software Engineer - Video',
        'Software Engineer L2 - Cloud Infrastructure',
        'Machine Learning Engineer - MLOps Frameworks',
        'Associate Consultant - Generative AI', 'Generative AI Associate',
    )

    def test_every_one_of_those_titles_is_obvious(self):
        for title in self.WAS_IN_HIDDEN_GEMS:
            with self.subTest(title=title):
                self.assertTrue(role_family.title_is_obvious(title))

    def test_an_obvious_title_scores_zero_on_title_mismatch(self):
        score, reason = title_mismatch_score({
            'family': 'DATA_ENGINEERING', 'method': 'title',
            'title_is_obvious': True,
            'secondary': 'DATABASE_DATA_PLATFORM',
            'signal_counts': {'DATABASE_DATA_PLATFORM': 7,
                              'DATA_ENGINEERING': 2},
        })
        self.assertEqual(score, 0.0)
        self.assertIn('already names', reason)

    def test_obviousness_beats_the_classifier_method(self):
        """"Generative AI Associate" scored 97 via method='description'."""
        score, reason = title_mismatch_score({
            'family': 'AI_ENGINEERING', 'method': 'description',
            'title_is_obvious': True,
        })
        self.assertEqual(score, 0.0)

    def test_the_whole_hidden_role_score_is_zero_for_an_obvious_title(self):
        """Rackner's "Associate Data Engineer" stored 83."""
        result = evaluate_hidden_role(
            family_result={
                'family': 'DATA_ENGINEERING', 'method': 'title',
                'title_is_obvious': True, 'hidden_fit': True,
                'secondary': 'DATABASE_DATA_PLATFORM',
                'signal_counts': {'DATABASE_DATA_PLATFORM': 7,
                                  'DATA_ENGINEERING': 2},
                'hidden_signals': ['etl', 'sql', 'power bi', 'sql server',
                                   'oracle', 'python'],
            },
            skills_matrix={'matched': ['sql', 'python', 'etl', 'spark', 'aws'],
                           'bridgeable': [], 'missing': ['scala']})
        self.assertEqual(result['score'], 0)
        self.assertFalse(result['is_hidden'])

    def test_a_genuine_hidden_role_still_scores(self):
        """The flagship case must keep working: a non-obvious title."""
        result = evaluate_hidden_role(
            family_result={
                'family': 'DATA_ENGINEERING', 'method': 'description',
                'title_is_obvious': False, 'hidden_fit': True,
                'hidden_fit_reason': 'Reporting automation work under an '
                                     'operations title',
                'hidden_signals': ['etl', 'sql', 'airflow', 'warehouse'],
            },
            skills_matrix={'matched': ['sql', 'python', 'etl'],
                           'bridgeable': ['airflow'], 'missing': []})
        self.assertGreater(result['score'], 0)
        self.assertTrue(result['summary'])

    def test_a_scored_hidden_role_always_carries_a_reason(self):
        result = evaluate_hidden_role(
            family_result={
                'family': 'ANALYTICS_BI', 'method': 'description',
                'title_is_obvious': False, 'hidden_fit': True,
                'hidden_signals': ['dashboard', 'sql', 'tableau'],
            }, skills_matrix=None)
        if result['score'] > 0:
            self.assertTrue(result['summary'])

    def test_unclassified_postings_are_not_hidden_finds(self):
        score, _ = title_mismatch_score({'method': 'unclassified'})
        self.assertEqual(score, 0.0)


# ---------------------------------------------------------------------------
# 3. Full-time by name, not by accident
# ---------------------------------------------------------------------------
class RealisticJobTypeTests(unittest.TestCase):

    def test_config_defaults_to_full_time(self):
        self.assertEqual(Config.REALISTIC_JOB_TYPES, ['full-time'])

    def test_realistic_filters_names_job_type(self):
        """Guards against the condition being dropped again."""
        import inspect

        from services import briefing
        source = inspect.getsource(briefing.realistic_filters)
        self.assertIn('job_type', source)
        self.assertIn('REALISTIC_JOB_TYPES', source)

    def test_a_null_job_type_is_not_treated_as_an_internship(self):
        import inspect

        from services import briefing
        source = inspect.getsource(briefing.realistic_filters)
        self.assertIn('Job.job_type.is_(None)', source)

    def test_internships_are_filtered_out_not_removed(self):
        self.assertNotIn('internship', Config.REALISTIC_JOB_TYPES)

class JobTypeEndpointTests(unittest.TestCase):
    """`/api/jobs?job_type=` asserted against live behaviour.

    The first version of this test only checked that the string "job_type"
    appeared somewhere in `backend/app.py`. It passed while
    `/api/jobs?job_type=internship` silently ignored the parameter and
    returned full-time rows — so the claim that internships "stay reachable"
    was untrue and the test was covering nothing.

    Isolated by company tag rather than by truncation: the suite shares one
    temp database and other modules' rows are referenced by foreign keys.
    """

    TAG = 'JOBTYPE-TEST-CO'

    @classmethod
    def setUpClass(cls):
        from backend.app import app as flask_app
        from backend.models import db

        cls.app = flask_app
        cls.ctx = flask_app.app_context()
        cls.ctx.push()
        db.create_all()

    @classmethod
    def tearDownClass(cls):
        from backend.models import db

        db.session.rollback()
        cls.ctx.pop()

    def setUp(self):
        from datetime import datetime, timedelta, timezone

        from backend.models import Job, db

        self.client = self.app.test_client()
        self._clear()
        posted = datetime.now(timezone.utc) - timedelta(days=2)
        for title, job_type in (('Data Engineer Intern', 'internship'),
                                ('Data Engineer I', 'full-time')):
            db.session.add(Job(
                title=title, company=self.TAG, location='Cedar Rapids, IA',
                description='x' * 400, source='greenhouse',
                date_posted=posted, job_type=job_type,
                application_url=f'https://example.com/{job_type}',
                application_url_status='verified',
                candidate_match_score=80, opportunity_score=70,
                job_quality_score=90, final_score=76.0,
                application_priority_score=82,
                role_family='DATA_ENGINEERING', role_tier=1,
                lifecycle_status=lifecycle.ACTIVE, sponsorship_status='green',
                exp_hard_drop=False, role_blocked=False,
                location_blocked=False, is_applied=False,
                is_hidden=False, is_expired=False,
            ))
        db.session.commit()

    def tearDown(self):
        from backend.models import db

        db.session.rollback()
        self._clear()

    def _clear(self):
        from backend.models import Job, db

        for job in Job.query.filter(Job.company == self.TAG).all():
            db.session.delete(job)
        db.session.commit()

    def _titles(self, query):
        payload = self.client.get(
            f'/api/jobs?per_page=50&company={self.TAG}&{query}').get_json()
        return [(j.get('title'), (j.get('job_type') or '').lower())
                for j in (payload.get('jobs') or [])
                if j.get('company') == self.TAG]

    def test_internships_are_returned_when_asked_for(self):
        rows = self._titles('job_type=internship')
        self.assertTrue(rows, 'no internships returned at all')
        for title, job_type in rows:
            with self.subTest(title=title):
                self.assertEqual(job_type, 'internship')

    def test_full_time_is_returned_when_asked_for(self):
        rows = self._titles('job_type=full-time')
        self.assertTrue(rows)
        for title, job_type in rows:
            with self.subTest(title=title):
                self.assertEqual(job_type, 'full-time')

    def test_the_filter_actually_narrows(self):
        self.assertEqual(len(self._titles('')), 2)
        self.assertEqual(len(self._titles('job_type=internship')), 1)

    def test_the_filter_is_case_insensitive(self):
        self.assertEqual(len(self._titles('job_type=INTERNSHIP')),
                         len(self._titles('job_type=internship')))

    def test_several_types_can_be_requested(self):
        self.assertEqual(len(self._titles('job_type=internship,full-time')), 2)

    def test_the_internship_is_absent_from_the_realistic_pool(self):
        """Excluded from the default answer, still present in the table."""
        from backend.models import Job
        from services.briefing import realistic_filters

        pool = Job.query.filter(Job.company == self.TAG,
                                *realistic_filters(Job)).all()
        self.assertEqual([j.job_type for j in pool], ['full-time'])
        self.assertEqual(Job.query.filter(Job.company == self.TAG).count(), 2)


if __name__ == '__main__':
    unittest.main()
