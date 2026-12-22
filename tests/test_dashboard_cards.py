"""Today cards carry what the card renders; the detail view keeps everything.

/api/dashboard used to serialize every scoring breakdown for 36 cards
(~470 KB). Responses past ~384 KB were being cut off on the user's loopback,
so `services.dashboard.card_dict` drops the breakdowns no card reads. These
tests pin both halves of that trade: the card keeps the verdict, matched
refusal evidence and ranking fields, and /api/jobs/<id> still serves every
breakdown the detail modal shows.
"""

import json
import os
import re
import sys
import unittest

os.environ.setdefault('JOBTRACKER_TEST', '1')
os.environ.setdefault('JOBTRACKER_DISABLE_STARTUP_TASKS', '1')

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app import app, db  # noqa: E402
from backend.models import Job  # noqa: E402
from services import priority  # noqa: E402
from services.dashboard import CARD_OMITTED_FIELDS, card_dict  # noqa: E402
from tests.test_dashboard_phase5 import make_job  # noqa: E402

TAG = 'DashboardCardTestCo'
APP_JS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      'frontend', 'static', 'js', 'app.js')

REFUSAL = {
    'status': 'failed',
    'failures': [{
        'check': 'authorization',
        'reason': 'Hard sponsorship/authorization failure: Employer states it will '
                  'not sponsor ("unable to provide visa sponsorship")',
        'evidence': 'We are unable to provide visa sponsorship for this position.',
        'matched_text': 'unable to provide visa sponsorship',
    }],
    'open_items': [{'check': 'opt', 'status': 'unknown', 'reason': 'not stated',
                    'questions': ['Does the employer hire candidates on post-completion OPT?'],
                    'details': {'e_verify': {'state': 'unknown'}}}],
}
BREAKDOWNS = dict(
    priority_breakdown=json.dumps({'eligibility': REFUSAL, 'components': {'fit': 40}}),
    hidden_role_breakdown=json.dumps({'title_mismatch': 0}),
    readiness_breakdown=json.dumps({'resume': 50}),
    opportunity_breakdown=json.dumps({'freshness': 90}),
    match_breakdown=json.dumps({'skills': {'score': 80, 'weight': 0.3}}),
    discovery_breakdown=json.dumps({'reasons': ['Found on an employer board'],
                                    'breakdown': {'source': 70}, 'weights': {'source': 0.3}}),
)

#: Every job field a Today card reads (smartJobCard and its chip helpers).
CARD_FIELDS = (
    'id', 'title', 'company', 'location', 'application_recommendation',
    'application_priority_score', 'candidate_match_score', 'final_score',
    'eligibility', 'apply_status_detail', 'can_apply', 'can_apply_label',
    'application_url', 'application_url_status', 'sponsorship_status',
    'match_reasons', 'match_gaps', 'match_risks', 'match_is_provisional',
    'role_family', 'role_family_label', 'lifecycle_status', 'freshness_category',
    'hidden_role_score', 'discovery_score', 'discovery_breakdown',
)


class CardFieldTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()

    @classmethod
    def tearDownClass(cls):
        db.session.rollback()
        cls.ctx.pop()

    def setUp(self):
        self.client = app.test_client()
        self._clear()

    def tearDown(self):
        db.session.rollback()
        self._clear()

    def _clear(self):
        for job in Job.query.filter(Job.company == TAG).all():
            db.session.delete(job)
        db.session.commit()

    def _add(self, **overrides):
        overrides.setdefault('company', TAG)
        job = make_job(**{**BREAKDOWNS, **overrides})
        db.session.add(job)
        db.session.commit()
        return job

    def test_card_drops_only_the_unused_breakdowns(self):
        job = self._add()
        full, card = job.to_dict(summary=True), card_dict(job)
        for field in CARD_OMITTED_FIELDS:
            self.assertNotIn(field, card)
        # Nothing else is removed.
        self.assertEqual(set(full) - set(card), set(CARD_OMITTED_FIELDS) & set(full))
        for field in CARD_FIELDS:
            self.assertIn(field, card, field)
        self.assertEqual(card['discovery_breakdown'], {'reasons': ['Found on an employer board']})

    def test_card_keeps_the_verdict_and_the_matched_refusal_words(self):
        card = card_dict(self._add(application_recommendation=priority.REC_SKIP))
        self.assertEqual(card['eligibility']['status'], 'failed')
        failure = card['eligibility']['failures'][0]
        self.assertEqual(failure['matched_text'], 'unable to provide visa sponsorship')
        self.assertIn('unable to provide visa sponsorship', failure['evidence'])
        self.assertEqual(card['eligibility']['open_items'][0]['questions'],
                         ['Does the employer hire candidates on post-completion OPT?'])
        self.assertEqual(card['application_recommendation'], priority.REC_SKIP)

    def test_dashboard_api_serves_slim_cards_with_ranking_intact(self):
        job = self._add(application_recommendation=priority.REC_REVIEW,
                        application_priority_score=99.9)
        body = self.client.get('/api/dashboard?limit=50').get_json()
        cards = [c for s in body['sections'] for c in s['jobs'] if c['id'] == job.id]
        self.assertTrue(cards, 'test job should appear in a Today section')
        for card in cards:
            for field in CARD_OMITTED_FIELDS:
                self.assertNotIn(field, card)
            self.assertEqual(card['application_priority_score'], 99.9)
        review = next(s for s in body['sections'] if s['key'] == 'review')
        scores = [c['application_priority_score'] or 0 for c in review['jobs']]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_detail_view_still_has_every_breakdown_and_the_evidence(self):
        job = self._add()
        detail = self.client.get(f'/api/jobs/{job.id}').get_json()
        detail = detail.get('job', detail)
        for field in ('priority_breakdown', 'hidden_role_breakdown', 'readiness_breakdown',
                      'opportunity_breakdown', 'match_breakdown', 'skill_gap_matrix'):
            self.assertIn(field, detail, field)
        self.assertEqual(detail['match_breakdown']['skills']['score'], 80)
        self.assertEqual(set(detail['discovery_breakdown']), {'reasons', 'breakdown', 'weights'})
        self.assertEqual(detail['eligibility']['failures'][0]['matched_text'],
                         'unable to provide visa sponsorship')


class FrontendContractTests(unittest.TestCase):
    """A dropped field must not be read anywhere but the detail modal,
    which fetches /api/jobs/<id> itself (app.js `openJobModal`)."""

    def test_omitted_fields_are_only_read_by_the_detail_modal(self):
        src = open(APP_JS, encoding='utf-8').read()
        modal = re.search(r'async function openJobModal\(.*?\n}\n', src, re.S)
        self.assertIsNotNone(modal)
        self.assertIn('fetchAPI(`/jobs/${jobId}`)', modal.group(0))
        outside = src.replace(modal.group(0), '')
        for field in CARD_OMITTED_FIELDS:
            self.assertNotIn(field, outside, f'{field} is read outside openJobModal')

    def test_cards_read_only_the_reasons_of_the_discovery_breakdown(self):
        src = open(APP_JS, encoding='utf-8').read()
        uses = set(re.findall(r'discovery_breakdown\.(\w+)', src))
        self.assertEqual(uses, {'reasons'})


if __name__ == '__main__':
    unittest.main()
