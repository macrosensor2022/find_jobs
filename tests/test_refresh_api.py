"""The refresh surface the dashboard reads, end to end over the API.

What these protect:

* ``/api/refresh/status`` answers "when did the site last update, and when does
  it update next" from *persisted* run history, so the answer survives a
  restart.
* A refresh cannot be started twice at once, and the second caller is told.
* "New" is keyed on ``first_seen``, so a rediscovered old posting can never be
  counted as new (§15).
* ``/api`` responses are never cacheable — a 304 from a browser cache is
  exactly the "I refreshed and nothing changed" symptom (§30).
* ``sort_by=fresh_first`` puts a fresh, well-matched job above a stale higher
  scorer without altering any stored score (§12).
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault('JOBTRACKER_TEST', '1')
os.environ.setdefault('JOBTRACKER_DISABLE_STARTUP_TASKS', '1')

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import scrape_state  # noqa: E402
from backend.app import app, db  # noqa: E402
from backend.models import Job, Preference, SearchRun, SourceRun  # noqa: E402
from services import lifecycle, priority, refresh as refresh_service  # noqa: E402
from services import source_health  # noqa: E402

TAG = 'REFRESH-TEST-CO'


def _now():
    return datetime.now(timezone.utc)


def _ago(**kwargs):
    return _now() - timedelta(**kwargs)


def make_job(**overrides):
    base = dict(
        title='Data Engineer I', company=TAG,
        location='Cedar Rapids, IA', description='x' * 400,
        source='foorilla', date_posted=_ago(days=2),
        job_type='full-time', is_remote=False, remote_type='onsite',
        application_url='https://example.com/apply',
        application_url_status='verified',
        candidate_match_score=80, opportunity_score=70, job_quality_score=90,
        final_score=76.0, application_priority_score=82,
        application_recommendation=priority.REC_APPLY_NOW,
        role_family='DATA_ENGINEERING', role_tier=1,
        industry='INSURANCE', industry_label='Insurance',
        hidden_role_score=0, discovery_score=50,
        match_confidence='high', match_measured_weight=0.95,
        lifecycle_status=lifecycle.ACTIVE,
        is_hidden=False, is_expired=False, is_applied=False,
        is_not_interested=False, sponsorship_status='green',
        first_seen=_ago(days=2), last_seen=_now(), source_count=1,
        date_scraped=_ago(days=2),
    )
    base.update(overrides)
    return Job(**base)


class RefreshApiTestCase(unittest.TestCase):
    """Isolated by tag, not by truncation — the suite shares one database."""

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
        scrape_state._state['status'] = 'idle'

    def tearDown(self):
        db.session.rollback()
        self._clear()
        scrape_state._state['status'] = 'idle'

    def _clear(self):
        for job in Job.query.filter(Job.company == TAG).all():
            db.session.delete(job)
        for run in SearchRun.query.filter(SearchRun.trigger == 'refresh-test').all():
            SourceRun.query.filter_by(search_run_id=run.id).delete()
            db.session.delete(run)
        for row in Preference.query.filter(
            Preference.key == refresh_service.LAST_VISIT_KEY
        ).all():
            db.session.delete(row)
        db.session.commit()

    def add(self, **overrides):
        job = make_job(**overrides)
        db.session.add(job)
        db.session.commit()
        return job

    def add_run(self, status='completed', started=None, completed=None,
                new_jobs=5, sources=(('foorilla', 'success', 100, 5),)):
        run = SearchRun(
            trigger='refresh-test', status=status,
            started_at=started or _ago(hours=2),
            completed_at=completed if completed is not None else _ago(hours=2),
            jobs_accepted=new_jobs, jobs_discovered=180, duplicates=41,
            jobs_matched=60, jobs_rejected=120, jobs_stale=30,
        )
        db.session.add(run)
        db.session.commit()
        for name, source_status, discovered, accepted in sources:
            db.session.add(SourceRun(
                search_run_id=run.id, source=name, status=source_status,
                jobs_discovered=discovered, jobs_accepted=accepted,
                duplicates=3, jobs_rejected=7,
                started_at=run.started_at, completed_at=run.completed_at,
            ))
        db.session.commit()
        return run


class StatusEndpoint(RefreshApiTestCase):
    def test_reports_the_last_run_with_a_human_age(self):
        self.add_run(started=_ago(hours=2, minutes=14),
                     completed=_ago(hours=2, minutes=14))
        body = self.client.get('/api/refresh/status').get_json()
        last = body['last_run']
        self.assertEqual(last['trigger'], 'refresh-test')
        self.assertEqual(last['status'], 'completed')
        self.assertEqual(last['age_text'], '2h 14m')

    def test_counts_sources_by_outcome_without_conflating_them(self):
        """§11: empty is not broken, and failed is not empty."""
        self.add_run(sources=(
            ('foorilla', source_health.STATUS_SUCCESS, 100, 5),
            ('themuse', source_health.STATUS_EMPTY, 0, 0),
            ('remoteok', source_health.STATUS_FAILED, 0, 0),
            ('adzuna', source_health.STATUS_DISABLED, 0, 0),
        ))
        last = self.client.get('/api/refresh/status').get_json()['last_run']
        self.assertEqual(last['sources_successful'], 1)
        self.assertEqual(last['sources_empty'], 1)
        self.assertEqual(last['sources_failed'], 1)
        self.assertEqual(last['sources_disabled'], 1)
        # Disabled sources were not attempted; the other three were.
        self.assertEqual(last['sources_attempted'], 3)

    def test_reports_the_refresh_counters_the_dashboard_shows(self):
        self.add_run(new_jobs=37)
        last = self.client.get('/api/refresh/status').get_json()['last_run']
        self.assertEqual(last['new_jobs'], 37)
        self.assertEqual(last['duplicates'], 41)
        self.assertEqual(last['existing_refreshed'], 41)
        self.assertEqual(last['rejected'], 120)
        self.assertEqual(last['too_old'], 30)

    def test_surfaces_the_last_failure_separately_from_the_last_run(self):
        self.add_run(status='failed', started=_ago(hours=9),
                     completed=_ago(hours=9))
        self.add_run(status='completed', started=_ago(hours=1),
                     completed=_ago(hours=1))
        body = self.client.get('/api/refresh/status').get_json()
        self.assertEqual(body['last_run']['status'], 'completed')
        self.assertEqual(body['last_failed_run']['status'], 'failed')

    def test_a_run_that_never_reported_back_reads_as_interrupted(self):
        self.add_run(status='running', started=_ago(hours=12), completed=None)
        body = self.client.get('/api/refresh/status').get_json()
        self.assertEqual(body['last_run']['status'], 'interrupted')

    def test_includes_the_schedule_and_the_source_roster(self):
        body = self.client.get('/api/refresh/status').get_json()
        self.assertIn('schedule', body)
        self.assertIn('next_run_at', body['schedule'])
        names = {s['source'] for s in body['sources']}
        self.assertIn('foorilla', names)

    def test_reports_the_pool_as_it_stands_now(self):
        self.add(date_posted=_ago(days=1))
        body = self.client.get('/api/refresh/status').get_json()
        pool = body['pool']
        self.assertGreater(pool['total'], 0)
        self.assertIn('NEW', pool['freshness'])
        self.assertIn('ACTIVE', pool['lifecycle'])

    def test_survives_an_empty_history(self):
        body = self.client.get('/api/refresh/status').get_json()
        self.assertIn('in_progress', body)
        self.assertIn('pool', body)


class NewSinceLastVisit(RefreshApiTestCase):
    def test_counts_a_genuinely_new_find(self):
        visit = refresh_service.set_last_visit(db.session, Preference,
                                               when=_ago(hours=3))
        self.add(first_seen=_ago(hours=1), date_scraped=_ago(hours=1))
        rows = refresh_service.new_since(Job, visit)
        self.assertEqual([j.company for j in rows if j.company == TAG], [TAG])

    def test_a_rediscovered_old_posting_is_not_new(self):
        """§15: last_seen moves on rediscovery; first_seen never does."""
        visit = refresh_service.set_last_visit(db.session, Preference,
                                               when=_ago(hours=3))
        self.add(first_seen=_ago(days=40), date_scraped=_ago(days=40),
                 last_seen=_now(), date_posted=_ago(days=3))
        rows = refresh_service.new_since(Job, visit)
        self.assertEqual([j.id for j in rows if j.company == TAG], [])

    def test_a_score_change_does_not_make_a_job_new(self):
        visit = refresh_service.set_last_visit(db.session, Preference,
                                               when=_ago(hours=3))
        job = self.add(first_seen=_ago(days=10), date_scraped=_ago(days=10))
        job.final_score = 99.0
        job.scored_at = _now()
        db.session.commit()
        rows = refresh_service.new_since(Job, visit)
        self.assertEqual([j.id for j in rows if j.company == TAG], [])

    def test_marking_the_feed_seen_resets_the_window(self):
        self.add(first_seen=_ago(hours=1), date_scraped=_ago(hours=1))
        refresh_service.set_last_visit(db.session, Preference, when=_ago(hours=3))
        before = refresh_service.new_since(Job, _ago(hours=3))
        self.assertTrue(any(j.company == TAG for j in before))

        response = self.client.post('/api/refresh/seen')
        self.assertEqual(response.status_code, 200)
        visit = refresh_service.get_last_visit(db.session, Preference)
        after = refresh_service.new_since(Job, visit)
        self.assertFalse(any(j.company == TAG for j in after))

    def test_status_falls_back_to_the_last_refresh_when_never_visited(self):
        self.add_run(completed=_ago(hours=1))
        body = self.client.get('/api/refresh/status').get_json()
        self.assertEqual(body['new_since']['basis'], 'last_successful_refresh')

    def test_the_fallback_window_opens_when_the_run_started_not_when_it_ended(self):
        """Otherwise it always reports zero: a run stores rows before it ends."""
        run = self.add_run(started=_ago(hours=2), completed=_ago(hours=1))
        found_mid_run = self.add(first_seen=_ago(minutes=90),
                                 date_scraped=_ago(minutes=90))
        body = self.client.get('/api/refresh/status').get_json()
        self.assertIn(found_mid_run.id, body['new_since']['job_ids'])
        self.assertEqual(
            body['new_since']['since'],
            run.started_at.replace(tzinfo=timezone.utc).isoformat(),
        )

    def test_status_prefers_the_recorded_visit_once_there_is_one(self):
        self.add_run(completed=_ago(hours=1))
        self.client.post('/api/refresh/seen')
        body = self.client.get('/api/refresh/status').get_json()
        self.assertEqual(body['new_since']['basis'], 'last_visit')


class ManualRefresh(RefreshApiTestCase):
    def test_a_second_refresh_is_refused_while_one_is_running(self):
        scrape_state.begin(trigger='scheduled', sources=['foorilla'])
        try:
            response = self.client.post('/api/refresh/now', json={})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.get_json()['trigger'], 'scheduled')
        finally:
            scrape_state._state['status'] = 'idle'

    def test_the_slot_is_claimed_inside_the_request_not_in_the_worker(self):
        """Two rapid clicks must not both be told "started"."""
        captured = {}

        def _fake_thread(target=None, daemon=None, name=None):
            captured['target'] = target

            class _Noop:
                def start(self_inner):
                    captured['started'] = True

            return _Noop()

        import backend.app as app_module

        real_thread = app_module.threading.Thread
        app_module.threading.Thread = _fake_thread
        try:
            first = self.client.post('/api/refresh/now', json={})
            self.assertEqual(first.status_code, 202)
            # The worker has not run yet — exactly the race window.
            second = self.client.post('/api/refresh/now', json={})
            self.assertEqual(second.status_code, 409)
        finally:
            app_module.threading.Thread = real_thread
            scrape_state._state['status'] = 'idle'

    def test_status_reports_a_refresh_in_progress(self):
        scrape_state.begin(trigger='manual', sources=['foorilla'])
        try:
            body = self.client.get('/api/refresh/status').get_json()
            self.assertTrue(body['in_progress'])
            self.assertEqual(body['current']['trigger'], 'manual')
        finally:
            scrape_state._state['status'] = 'idle'


class CacheHeaders(RefreshApiTestCase):
    def test_api_responses_are_not_cacheable(self):
        for path in ('/api/refresh/status', '/api/stats', '/api/jobs?per_page=1',
                     '/api/dashboard', '/api/briefing?limit=1'):
            response = self.client.get(path)
            self.assertIn(
                'no-store', response.headers.get('Cache-Control', ''),
                f'{path} may be cached by the browser',
            )

    def test_a_conditional_get_is_not_answered_from_a_cache(self):
        first = self.client.get('/api/stats')
        etag = first.headers.get('ETag')
        second = self.client.get('/api/stats',
                                 headers={'If-None-Match': etag} if etag else {})
        self.assertEqual(second.status_code, 200)


class FreshFirstSorting(RefreshApiTestCase):
    def test_a_fresh_strong_match_outranks_a_stale_higher_scorer(self):
        """§12 — without touching either stored score."""
        stale = self.add(title='Stale Data Engineer', final_score=95.0,
                         date_posted=_ago(days=21), first_seen=_ago(days=21),
                         date_scraped=_ago(days=21))
        fresh = self.add(title='Fresh Data Engineer', final_score=88.0,
                         date_posted=_ago(hours=20), first_seen=_ago(hours=20),
                         date_scraped=_ago(hours=20))

        body = self.client.get(
            f'/api/jobs?sort_by=fresh_first&per_page=100&company={TAG}'
        ).get_json()
        order = [j['id'] for j in body['jobs']]
        self.assertLess(order.index(fresh.id), order.index(stale.id))

        # The stored scores are untouched — this is ordering, not rescoring.
        self.assertEqual(db.session.get(Job, stale.id).final_score, 95.0)
        self.assertEqual(db.session.get(Job, fresh.id).final_score, 88.0)

    def test_default_sorting_still_leads_with_score(self):
        stale = self.add(title='Stale Data Engineer', final_score=95.0,
                         date_posted=_ago(days=21))
        self.add(title='Fresh Data Engineer', final_score=88.0,
                 date_posted=_ago(hours=20))
        body = self.client.get(
            f'/api/jobs?per_page=100&company={TAG}'
        ).get_json()
        self.assertEqual(body['jobs'][0]['id'], stale.id)

    def test_within_one_freshness_band_the_better_match_wins(self):
        weak = self.add(title='Weak', final_score=60.0, date_posted=_ago(hours=30))
        strong = self.add(title='Strong', final_score=90.0, date_posted=_ago(hours=4))
        body = self.client.get(
            f'/api/jobs?sort_by=fresh_first&per_page=100&company={TAG}'
        ).get_json()
        order = [j['id'] for j in body['jobs']]
        self.assertLess(order.index(strong.id), order.index(weak.id))

    def test_an_unknown_posting_date_is_not_treated_as_ancient(self):
        unknown = self.add(title='No date', final_score=80.0, date_posted=None)
        ancient = self.add(title='Ancient', final_score=99.0,
                           date_posted=_ago(days=200))
        body = self.client.get(
            f'/api/jobs?sort_by=fresh_first&per_page=100&company={TAG}'
            '&include_inactive=true&include_expired=true'
        ).get_json()
        order = [j['id'] for j in body['jobs']]
        self.assertLess(order.index(unknown.id), order.index(ancient.id))

    def test_newest_found_sorts_on_first_seen(self):
        old_find = self.add(title='Found long ago', first_seen=_ago(days=9),
                            date_scraped=_ago(days=9))
        new_find = self.add(title='Found today', first_seen=_ago(hours=2),
                            date_scraped=_ago(hours=2))
        body = self.client.get(
            f'/api/jobs?sort_by=newest_found&per_page=100&company={TAG}'
        ).get_json()
        order = [j['id'] for j in body['jobs']]
        self.assertLess(order.index(new_find.id), order.index(old_find.id))


class UndisclosedEmployers(RefreshApiTestCase):
    """A placeholder employer must never be ranked as if it were a company."""

    def test_employer_radar_excludes_the_placeholder(self):
        from scrapers.foorilla_scraper import UNDISCLOSED_COMPANY
        from services.analytics import employer_radar

        for i in range(6):
            job = make_job(company=UNDISCLOSED_COMPANY, title=f'Role {i}',
                           job_url=f'https://foorilla.com/hiring/jobs/x-{i}/')
            db.session.add(job)
        db.session.commit()
        try:
            radar = employer_radar(db, Job, days=30, limit=12)
            names = [e['company'] for e in radar['active_employers']]
            self.assertNotIn(UNDISCLOSED_COMPANY, names)
            self.assertGreaterEqual(radar['undisclosed_employer_roles'], 6)
        finally:
            for job in Job.query.filter(Job.company == UNDISCLOSED_COMPANY).all():
                db.session.delete(job)
            db.session.commit()

    def test_a_named_employer_is_still_ranked(self):
        from services.analytics import employer_radar

        db.session.add(make_job(company=TAG))
        db.session.commit()
        radar = employer_radar(db, Job, days=30, limit=20)
        self.assertIn(TAG, [e['company'] for e in radar['active_employers']])


class ApiAgreement(RefreshApiTestCase):
    """§31 — the endpoints must describe the same database."""

    def test_refresh_and_stats_agree_on_the_visible_pool(self):
        self.add(date_posted=_ago(days=1))
        refresh = self.client.get('/api/refresh/status').get_json()
        stats = self.client.get('/api/stats').get_json()
        self.assertEqual(refresh['pool']['visible'], stats['total_jobs'])

    def test_hidden_rows_are_retained_in_the_total_but_not_the_visible_count(self):
        """§17: retained, not deleted — so the two numbers must differ."""
        before = self.client.get('/api/refresh/status').get_json()['pool']
        self.add(is_hidden=True)
        after = self.client.get('/api/refresh/status').get_json()['pool']
        self.assertEqual(after['total'], before['total'] + 1)
        self.assertEqual(after['visible'], before['visible'])

    def test_schedule_and_refresh_agree_about_the_last_run(self):
        """A fresh process has no in-memory run; both must still name it."""
        scrape_state._state.update({'last_completed_at': None,
                                    'last_status': None, 'last_trigger': None})
        self.add_run(status='completed', started=_ago(hours=1),
                     completed=_ago(hours=1))
        schedule = self.client.get('/api/schedule').get_json()['status']
        refresh = self.client.get('/api/refresh/status').get_json()['last_run']
        self.assertEqual(schedule['last_run_at'], refresh['completed_at'])
        self.assertEqual(schedule['last_run_trigger'], refresh['trigger'])
        self.assertEqual(schedule['last_run_source'], 'search_run_history')

    def test_schedule_prefers_this_process_when_it_has_run_one(self):
        scrape_state._state.update({
            'last_completed_at': _now().isoformat(),
            'last_status': 'completed', 'last_trigger': 'scheduled',
        })
        try:
            status = self.client.get('/api/schedule').get_json()['status']
            self.assertEqual(status['last_run_source'], 'this_process')
        finally:
            scrape_state._state.update({'last_completed_at': None,
                                        'last_status': None,
                                        'last_trigger': None})

    def test_a_new_job_shows_up_without_restarting_anything(self):
        before = self.client.get('/api/refresh/status').get_json()['pool']['total']
        self.add(title='Just discovered', first_seen=_now(), date_scraped=_now(),
                 date_posted=_ago(hours=1))
        after = self.client.get('/api/refresh/status').get_json()['pool']['total']
        self.assertEqual(after, before + 1)


if __name__ == '__main__':
    unittest.main()
