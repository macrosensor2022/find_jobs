"""Phase 5 dashboard: filtering, display contracts and honesty guarantees.

What these protect:

* **§7 filters** actually narrow, compose, and accept the pre-V2 stored
  aliases (a `career_family=MACHINE_LEARNING` request must still return rows
  saved as `AI_DATA`).
* **§9 history stays reachable.** CLOSED and STALE are out of the default
  dashboard but must not be unreachable — three independent gates used to
  filter them and the caller had to disable all three.
* **§11 freshness categories** are derived from the posting date only and must
  never be invented for a posting without one.
* **§4 provisional labelling** must be present and distinguishable.
* **§6** the canonical five-band mapping and the application workflow survive.
* **No regression** to any endpoint the dashboard did not touch.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault('JOBTRACKER_TEST', '1')
os.environ.setdefault('JOBTRACKER_DISABLE_STARTUP_TASKS', '1')

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app import app, db  # noqa: E402
from backend.models import Job  # noqa: E402
from config import careers  # noqa: E402
from config.settings import Config  # noqa: E402
from services import freshness, lifecycle, priority  # noqa: E402
from services.dashboard import (  # noqa: E402
    SECTION_META, SECTION_ORDER, build_dashboard, family_counts,
    freshness_counts, lifecycle_counts,
)


def _now():
    return datetime.now(timezone.utc)


def _ago(**kwargs):
    return _now() - timedelta(**kwargs)


def make_job(**overrides):
    """A scored, visible job. Overrides win."""
    base = dict(
        title='Data Engineer I', company='Insurance Mutual',
        location='Cedar Rapids, IA', description='x' * 400,
        source='greenhouse', date_posted=_ago(days=2),
        job_type='full-time', is_remote=False, remote_type='onsite',
        application_url='https://example.com/apply',
        application_url_status='verified',
        candidate_match_score=80, opportunity_score=70, job_quality_score=90,
        final_score=76.0, application_priority_score=82,
        application_recommendation=priority.REC_APPLY_NOW,
        role_family='DATA_ENGINEERING', role_tier=1,
        industry='INSURANCE', industry_label='Insurance', under_the_radar=False,
        hidden_role_score=0, discovery_score=50,
        match_confidence='high', match_measured_weight=0.95,
        lifecycle_status=lifecycle.ACTIVE,
        is_hidden=False, is_expired=False, is_applied=False,
        is_not_interested=False, sponsorship_status='green',
        first_seen=_ago(days=2), last_seen=_now(), source_count=1,
    )
    base.update(overrides)
    return Job(**base)


#: Every job this module creates carries this company name. The suite shares
#: one temp database, and other modules' rows are referenced by foreign keys
#: from `application`, `contact` and friends — so wiping `jobs` would both fail
#: and destroy their fixtures. Tagging instead keeps this module isolated
#: without touching anything it did not create.
TAG = 'PHASE5-TEST-CO'


class DashboardTestCase(unittest.TestCase):
    """Isolated by tag, not by truncation."""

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
        self._created = []
        self._clear_tagged()
        # Baselines, so assertions can be expressed as deltas over whatever
        # else happens to be in the shared pool.
        self.baseline = build_dashboard(self.models())

    def tearDown(self):
        db.session.rollback()
        self._clear_tagged()

    def _clear_tagged(self):
        for job in Job.query.filter(Job.company == TAG).all():
            db.session.delete(job)
        db.session.commit()

    def add(self, **overrides):
        overrides.setdefault('company', TAG)
        job = make_job(**overrides)
        db.session.add(job)
        db.session.commit()
        self._created.append(job.id)
        return job

    def models(self):
        return {'Job': Job}

    # -- helpers that scope results to this module's rows -------------------
    def totals(self, query=''):
        """Total from /api/jobs, scoped to this module's jobs."""
        url = f'/api/jobs?per_page=1&company={TAG}'
        if query:
            url += f'&{query}'
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200, query)
        return response.get_json()['total']

    def section_counts(self, **kwargs):
        """Per-section counts of *this module's* jobs only."""
        payload = build_dashboard(self.models(), **kwargs)
        return {
            section['key']: sum(1 for job in section['jobs']
                                if job.get('company') == TAG)
            for section in payload['sections']
        }

    def scope_delta(self, **kwargs):
        """Increase in `total_in_scope` versus the setUp baseline."""
        payload = build_dashboard(self.models(), **kwargs)
        base = self.baseline['scope']['total_in_scope'] if not kwargs else None
        if base is None:
            base = build_dashboard(self.models(), **kwargs)['scope']['total_in_scope']
            return payload['scope']['total_in_scope'], base
        return payload['scope']['total_in_scope'] - base


# ---------------------------------------------------------------------------
# §11 freshness categories
# ---------------------------------------------------------------------------
class FreshnessCategoryTests(unittest.TestCase):
    def test_boundaries(self):
        cases = [
            (0, freshness.NEW), (3, freshness.NEW), (7, freshness.NEW),
            (7.5, freshness.RECENT), (14, freshness.RECENT),
            (14.5, freshness.AGING), (30, freshness.AGING),
            (30.5, freshness.STALE_CATEGORY), (400, freshness.STALE_CATEGORY),
        ]
        for days, expected in cases:
            with self.subTest(days=days):
                self.assertEqual(
                    freshness.category_from_date(_ago(days=days)), expected)

    def test_missing_posting_date_is_unknown_never_a_band(self):
        """§3: never invent a posting date."""
        self.assertEqual(freshness.category_from_date(None),
                         freshness.UNKNOWN_CATEGORY)
        self.assertEqual(freshness.category_for(None),
                         freshness.UNKNOWN_CATEGORY)

    def test_every_category_has_a_label_and_detail(self):
        for category in freshness.CATEGORIES:
            with self.subTest(category=category):
                self.assertTrue(freshness.CATEGORY_LABELS[category])
                self.assertTrue(freshness.CATEGORY_DESCRIPTIONS[category])

    def test_default_scope_is_new_plus_recent(self):
        """§8"""
        self.assertEqual(set(freshness.DEFAULT_CATEGORIES),
                         {freshness.NEW, freshness.RECENT})

    def test_scoring_buckets_are_untouched(self):
        """§11: Phase 5 must not change scoring. The fine buckets feed the
        opportunity score and keep their original thresholds."""
        self.assertEqual(
            [label for _, label in Config.FRESHNESS_BUCKETS],
            ['hot', 'fresh', 'recent', 'aging', 'old', 'stale'])
        result = freshness.evaluate(_ago(hours=2))
        self.assertEqual(result['bucket'], 'hot')
        self.assertEqual(result['category'], freshness.NEW)

    def test_evaluate_reports_both_bucket_and_category(self):
        result = freshness.evaluate(_ago(days=10))
        self.assertEqual(result['bucket'], 'old')        # fine: 7-14d band
        self.assertEqual(result['category'], freshness.RECENT)  # coarse, §11
        self.assertTrue(result['category_label'])
        # The two vocabularies are deliberately different, and the coarse one
        # must not have replaced the fine one.
        self.assertNotIn(result['bucket'], freshness.CATEGORIES)


# ---------------------------------------------------------------------------
# Job payload / display contract (§5)
# ---------------------------------------------------------------------------
class JobPayloadTests(DashboardTestCase):
    def test_card_payload_carries_every_required_field(self):
        job = self.add()
        data = job.to_dict(summary=True)
        for field in ('candidate_match_score', 'opportunity_score',
                      'application_priority_score', 'application_recommendation',
                      'role_family', 'role_family_label',
                      'industry', 'industry_label',
                      'freshness_category', 'freshness_category_label',
                      'posted_age_text', 'posted_date_known',
                      'match_confidence', 'match_measured_weight',
                      'match_is_provisional',
                      'hidden_role_score', 'discovery_score',
                      'lifecycle_status', 'lifecycle_label', 'lifecycle_reason',
                      'can_apply', 'application_url'):
            with self.subTest(field=field):
                self.assertIn(field, data)

    def test_family_is_served_as_a_human_label(self):
        job = self.add(role_family='DATA_ENGINEERING')
        self.assertEqual(job.to_dict()['role_family_label'], 'Data Engineering')

    def test_legacy_family_value_still_resolves_to_a_label(self):
        job = self.add(role_family='AI_DATA')
        self.assertEqual(job.to_dict()['role_family_label'], 'Machine Learning')

    def test_unclassified_family_label_is_none_not_a_guess(self):
        job = self.add(role_family=None)
        self.assertIsNone(job.to_dict()['role_family_label'])

    def test_provisional_flag_reflects_measured_weight(self):
        prov = self.add(match_measured_weight=0.15)
        assessed = self.add(match_measured_weight=0.95)
        self.assertTrue(prov.to_dict()['match_is_provisional'])
        self.assertFalse(assessed.to_dict()['match_is_provisional'])

    def test_unscored_confidence_is_none_not_false(self):
        """A row never re-scored must not masquerade as assessed."""
        job = self.add(match_measured_weight=None)
        self.assertIsNone(job.to_dict()['match_is_provisional'])

    def test_freshness_category_matches_the_posting_date(self):
        for days, expected in ((1, 'NEW'), (10, 'RECENT'), (20, 'AGING'),
                               (60, 'STALE')):
            with self.subTest(days=days):
                job = self.add(date_posted=_ago(days=days))
                self.assertEqual(job.to_dict()['freshness_category'], expected)

    def test_unknown_posting_date_is_reported_as_unknown(self):
        job = self.add(date_posted=None)
        data = job.to_dict()
        self.assertEqual(data['freshness_category'], 'UNKNOWN')
        self.assertFalse(data['posted_date_known'])
        self.assertIsNone(data.get('posted_age_days'))

    def test_canonical_band_is_served_for_legacy_values(self):
        """§6 — the five-band mapping is preserved on read."""
        job = self.add(application_recommendation='APPLY')
        self.assertEqual(job.to_dict()['application_recommendation'],
                         priority.REC_HIGH_PRIORITY)


# ---------------------------------------------------------------------------
# §7 API filters
# ---------------------------------------------------------------------------
class ApiFilterTests(DashboardTestCase):
    def test_career_family_filter(self):
        self.add(role_family='DATA_ENGINEERING')
        self.add(role_family='SOFTWARE_ENGINEERING')
        self.assertEqual(self.totals('career_family=DATA_ENGINEERING'), 1)
        self.assertEqual(self.totals('career_family=SOFTWARE_ENGINEERING'), 1)
        self.assertEqual(
            self.totals('career_family=DATA_ENGINEERING,SOFTWARE_ENGINEERING'), 2)

    def test_career_family_filter_includes_legacy_aliases(self):
        self.add(role_family='AI_DATA')
        self.assertEqual(self.totals('career_family=MACHINE_LEARNING'), 1)

    def test_every_family_is_filterable(self):
        for key in careers.families():
            self.add(role_family=key)
        for key in careers.families():
            with self.subTest(family=key):
                self.assertEqual(self.totals(f'career_family={key}'), 1)

    def test_industry_filter(self):
        self.add(industry='MEDICAL_DEVICES')
        self.add(industry='INSURANCE')
        self.assertEqual(self.totals('industry=MEDICAL_DEVICES'), 1)

    def test_under_the_radar_filter(self):
        self.add(under_the_radar=True)
        self.add(under_the_radar=False)
        self.assertEqual(self.totals('under_the_radar=true'), 1)

    def test_remote_filter(self):
        self.add(remote_type='remote')
        self.add(remote_type='onsite')
        self.assertEqual(self.totals('remote=remote'), 1)
        self.assertEqual(self.totals('remote=any'), 2)

    def test_priority_band_filter(self):
        self.add(application_recommendation=priority.REC_APPLY_NOW)
        self.add(application_recommendation=priority.REC_REVIEW)
        self.assertEqual(self.totals('recommendation=APPLY NOW'), 1)
        self.assertEqual(self.totals('recommendation=REVIEW'), 1)

    def test_match_confidence_filter(self):
        self.add(match_measured_weight=0.15)
        self.add(match_measured_weight=0.95)
        self.assertEqual(self.totals('match_confidence=provisional'), 1)
        self.assertEqual(self.totals('match_confidence=assessed'), 1)

    def test_unscored_rows_match_neither_confidence_filter(self):
        self.add(match_measured_weight=None)
        self.assertEqual(self.totals('match_confidence=provisional'), 0)
        self.assertEqual(self.totals('match_confidence=assessed'), 0)

    def test_full_time_only_filter(self):
        self.add(job_type='full-time')
        self.add(job_type='internship')
        self.assertEqual(self.totals('full_time_only=true'), 1)

    def test_hidden_gems_filter(self):
        self.add(hidden_role_score=70)
        self.add(hidden_role_score=0)
        self.assertEqual(self.totals('hidden_gems=true'), 1)

    def test_min_discovery_filter(self):
        self.add(discovery_score=80)
        self.add(discovery_score=20)
        self.assertEqual(self.totals('min_discovery=60'), 1)

    def test_freshness_category_filter(self):
        self.add(date_posted=_ago(days=1))
        self.add(date_posted=_ago(days=10))
        self.add(date_posted=_ago(days=20))
        self.assertEqual(self.totals('freshness_category=NEW'), 1)
        self.assertEqual(self.totals('freshness_category=RECENT'), 1)
        self.assertEqual(self.totals('freshness_category=NEW,RECENT'), 2)

    def test_freshness_unknown_filter_selects_dateless_postings(self):
        self.add(date_posted=None)
        self.add(date_posted=_ago(days=1))
        self.assertEqual(self.totals('freshness_category=UNKNOWN'), 1)

    def test_filters_compose(self):
        self.add(role_family='DATA_ENGINEERING', remote_type='remote',
                 date_posted=_ago(days=1))
        self.add(role_family='DATA_ENGINEERING', remote_type='onsite',
                 date_posted=_ago(days=1))
        self.assertEqual(self.totals(
            'career_family=DATA_ENGINEERING&remote=remote&freshness_category=NEW'), 1)

    def test_unknown_filter_values_do_not_error(self):
        self.add()
        for query in ('career_family=NOT_A_FAMILY', 'industry=NOPE',
                      'remote=teleport', 'freshness_category=SOMEDAY',
                      'lifecycle_status=BOGUS', 'match_confidence=maybe'):
            with self.subTest(query=query):
                response = self.client.get(f'/api/jobs?per_page=1&{query}')
                self.assertEqual(response.status_code, 200)


# ---------------------------------------------------------------------------
# §9 lifecycle visibility
# ---------------------------------------------------------------------------
class LifecycleVisibilityTests(DashboardTestCase):
    def setUp(self):
        super().setUp()
        self.add(lifecycle_status=lifecycle.ACTIVE)
        self.add(lifecycle_status=lifecycle.NEEDS_VERIFICATION)
        self.add(lifecycle_status=lifecycle.CLOSED, is_expired=True)
        self.add(lifecycle_status=lifecycle.STALE, is_expired=True,
                 date_posted=_ago(days=60))

    def test_default_view_hides_closed_and_stale(self):
        self.assertEqual(self.totals(), 2)

    def test_closed_is_reachable_in_one_parameter(self):
        """§9 — history must not need three flags to unlock."""
        self.assertEqual(self.totals('lifecycle_status=CLOSED'), 1)

    def test_stale_is_reachable_in_one_parameter(self):
        self.assertEqual(self.totals('lifecycle_status=STALE'), 1)

    def test_stale_freshness_category_also_unlocks_history(self):
        self.assertEqual(self.totals('freshness_category=STALE'), 1)

    def test_include_inactive_returns_everything(self):
        self.assertEqual(self.totals('include_inactive=true'), 4)

    def test_active_statuses_are_filterable_individually(self):
        self.assertEqual(self.totals('lifecycle_status=ACTIVE'), 1)
        self.assertEqual(self.totals('lifecycle_status=NEEDS_VERIFICATION'), 1)


# ---------------------------------------------------------------------------
# Dashboard payload
# ---------------------------------------------------------------------------
class DashboardPayloadTests(DashboardTestCase):
    def test_sections_are_present_and_ordered(self):
        self.add()
        payload = build_dashboard(self.models())
        self.assertEqual([s['key'] for s in payload['sections']],
                         list(SECTION_ORDER))

    def test_every_section_explains_itself_even_when_empty(self):
        payload = build_dashboard(self.models())
        for section in payload['sections']:
            with self.subTest(section=section['key']):
                self.assertTrue(section['title'])
                self.assertTrue(section['detail'])
                self.assertTrue(section['empty_message'])

    def test_apply_now_section_holds_apply_now_jobs(self):
        self.add(application_recommendation=priority.REC_APPLY_NOW)
        self.add(application_recommendation=priority.REC_REVIEW)
        payload = build_dashboard(self.models())
        by_key = {s['key']: s for s in payload['sections']}
        self.assertEqual(by_key['apply_now']['count'], 1)
        self.assertEqual(by_key['review']['count'], 1)

    def test_legacy_band_lands_in_the_right_section(self):
        """§6 — a row stored as 'APPLY' belongs in High priority."""
        self.add(application_recommendation='APPLY')
        payload = build_dashboard(self.models())
        by_key = {s['key']: s for s in payload['sections']}
        self.assertEqual(by_key['high_priority']['count'], 1)

    def test_hidden_gems_section_requires_a_score(self):
        self.add(hidden_role_score=60)
        self.add(hidden_role_score=0)
        payload = build_dashboard(self.models())
        by_key = {s['key']: s for s in payload['sections']}
        self.assertEqual(by_key['hidden_gems']['count'], 1)

    def test_fresh_section_uses_the_posting_date(self):
        self.add(date_posted=_ago(hours=5))
        self.add(date_posted=_ago(days=5))
        self.assertEqual(self.section_counts()['fresh'], 1)

    def test_fresh_section_excludes_dateless_postings(self):
        """A posting with no date is never presented as just posted."""
        self.add(date_posted=None)
        self.assertEqual(self.section_counts()['fresh'], 0)

    def test_default_scope_is_new_and_recent(self):
        """§8 — AGING and older are excluded from the default scope."""
        base = self.baseline['scope']
        self.add(date_posted=_ago(days=1))     # NEW      -> in scope
        self.add(date_posted=_ago(days=10))    # RECENT   -> in scope
        self.add(date_posted=_ago(days=20))    # AGING    -> out of scope
        after = build_dashboard(self.models())['scope']
        self.assertEqual(after['total_in_scope'] - base['total_in_scope'], 2)
        self.assertEqual(after['total_active'] - base['total_active'], 3)
        self.assertEqual(
            after['excluded_by_scope'] - base['excluded_by_scope'], 1)

    def test_scope_note_states_what_was_left_out(self):
        self.add(date_posted=_ago(days=1))
        self.add(date_posted=_ago(days=20))
        payload = build_dashboard(self.models())
        self.assertIn('outside', payload['scope']['note'])

    def test_widening_the_scope_includes_older_postings(self):
        categories = ['NEW', 'RECENT', 'AGING']
        before = build_dashboard(
            self.models(), freshness_categories=categories)['scope']['total_in_scope']
        self.add(date_posted=_ago(days=20))
        after = build_dashboard(
            self.models(), freshness_categories=categories)['scope']['total_in_scope']
        self.assertEqual(after - before, 1)
        # ...and stays out of the default NEW+RECENT scope.
        self.assertEqual(
            build_dashboard(self.models())['scope']['total_in_scope'],
            self.baseline['scope']['total_in_scope'])

    def test_closed_and_stale_never_appear_in_any_section(self):
        """§9"""
        self.add(lifecycle_status=lifecycle.CLOSED, is_expired=True)
        self.add(lifecycle_status=lifecycle.STALE, is_expired=True)
        for key, count in self.section_counts().items():
            with self.subTest(section=key):
                self.assertEqual(count, 0)

    def test_all_seven_families_are_listed_even_at_zero(self):
        """§1 — the nav must not shrink when a lane is empty."""
        self.add(role_family='DATA_ENGINEERING')
        payload = build_dashboard(self.models())
        listed = [f['key'] for f in payload['families']]
        for key in careers.families():
            self.assertIn(key, listed)

    def test_family_counts_use_human_labels(self):
        self.add(role_family='DATA_ENGINEERING')
        counts = family_counts(self.models())
        entry = next(f for f in counts if f['key'] == 'DATA_ENGINEERING')
        self.assertEqual(entry['label'], 'Data Engineering')
        self.assertEqual(entry['count'], 1)

    def test_family_counts_fold_legacy_values(self):
        self.add(role_family='AI_DATA')
        counts = family_counts(self.models())
        entry = next(f for f in counts if f['key'] == 'MACHINE_LEARNING')
        self.assertEqual(entry['count'], 1)

    def test_family_filter_narrows_the_sections(self):
        self.add(role_family='DATA_ENGINEERING')
        self.add(role_family='SOFTWARE_ENGINEERING')
        payload = build_dashboard(self.models(), families=['DATA_ENGINEERING'])
        self.assertEqual(payload['scope']['total_in_scope'], 1)

    def test_provisional_and_assessed_are_counted_separately(self):
        """§4 — they must never be folded together."""
        self.add(match_measured_weight=0.15)
        self.add(match_measured_weight=0.95)
        payload = build_dashboard(self.models())
        self.assertEqual(payload['summary']['provisional'], 1)
        self.assertEqual(payload['summary']['assessed'], 1)

    def test_freshness_counts_cover_every_category(self):
        self.add(date_posted=_ago(days=1))
        counts = {c['category'] for c in freshness_counts(self.models())}
        self.assertEqual(counts, set(freshness.CATEGORIES))

    def test_lifecycle_counts_report_the_hidden_ones(self):
        """§9 — the user should know how much is being withheld."""
        self.add(lifecycle_status=lifecycle.STALE, is_expired=True)
        counts = {c['status']: c for c in lifecycle_counts(self.models())}
        self.assertEqual(counts['STALE']['count'], 1)
        self.assertTrue(counts['STALE']['hidden_by_default'])
        self.assertFalse(counts['ACTIVE']['hidden_by_default'])

    def test_thresholds_are_published_for_the_ui(self):
        payload = build_dashboard(self.models())
        thresholds = payload['thresholds']
        self.assertEqual(thresholds['apply_now'], Config.PRIORITY_BAND_APPLY_NOW)
        self.assertEqual(thresholds['confidence_min_weight'],
                         Config.PRIORITY_CONFIDENCE_MIN_WEIGHT)

    def test_all_five_bands_are_published(self):
        payload = build_dashboard(self.models())
        self.assertEqual([b['action'] for b in payload['bands']],
                         list(priority.ACTIONS))

    def test_build_dashboard_writes_nothing(self):
        job = self.add()
        before = (job.candidate_match_score, job.application_recommendation,
                  job.role_family, job.lifecycle_status)
        build_dashboard(self.models())
        db.session.refresh(job)
        self.assertEqual(
            (job.candidate_match_score, job.application_recommendation,
             job.role_family, job.lifecycle_status), before)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
class DashboardEndpointTests(DashboardTestCase):
    def test_dashboard_endpoint_shape(self):
        self.add()
        response = self.client.get('/api/dashboard')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        for key in ('generated_at', 'scope', 'summary', 'families',
                    'freshness', 'lifecycle', 'sections', 'bands',
                    'thresholds'):
            self.assertIn(key, payload)

    def test_dashboard_accepts_scope_parameters(self):
        self.add(date_posted=_ago(days=20), role_family='DATA_ENGINEERING')
        response = self.client.get(
            '/api/dashboard?freshness_category=AGING&career_family=DATA_ENGINEERING')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()['scope']['total_in_scope'], 1)

    def test_dashboard_limit_is_clamped(self):
        for _ in range(3):
            self.add()
        response = self.client.get('/api/dashboard?limit=99999')
        self.assertEqual(response.status_code, 200)

    def test_dashboard_survives_a_pool_with_nothing_in_scope(self):
        """Every section renders, with an explanation, rather than erroring."""
        response = self.client.get(
            '/api/dashboard?freshness_category=UNKNOWN&career_family=CLOUD_INFRASTRUCTURE')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(len(payload['sections']), len(SECTION_ORDER))
        for section in payload['sections']:
            self.assertTrue(section['empty_message'])

    def test_careers_config_endpoint(self):
        response = self.client.get('/api/config/careers')
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(len(payload['families']), 7)
        self.assertTrue(payload['industries'])
        self.assertTrue(payload['location_groups'])
        self.assertEqual(payload['priority_bands'], list(priority.ACTIONS))
        self.assertEqual(
            [f['key'] for f in payload['freshness_categories']],
            list(freshness.CATEGORIES))

    def test_existing_endpoints_still_respond(self):
        """No regression to anything the dashboard did not touch."""
        self.add()
        for path in ('/api/jobs', '/api/briefing', '/api/stats',
                     '/api/sources/metrics', '/api/schedule', '/api/followups',
                     '/api/applications', '/api/preferences', '/api/watchlist',
                     '/api/notifications', '/api/search/health',
                     '/api/analytics/employer-radar', '/api/config/states',
                     '/api/config/locations', '/api/config/keywords'):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 200)

    def test_briefing_still_reports_scoring_confidence(self):
        self.add(match_measured_weight=0.15)
        payload = self.client.get('/api/briefing').get_json()
        self.assertIn('scoring_confidence', payload)
        self.assertIn('recommendation_counts', payload)

    def test_index_page_renders(self):
        self.assertEqual(self.client.get('/').status_code, 200)


if __name__ == '__main__':
    unittest.main()
