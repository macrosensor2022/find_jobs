"""The actionable shortlist, concurrent discovery and requisition dedupe.

User brief, 2026-11-25. The calibration cases are the user's own:

1. A Master's-eligible 2027 data platform job with Python/SQL and unknown
   sponsorship ranks strongly, with the uncertainty shown.
2. An explicitly F-1-ineligible 2027 data engineer posting is excluded.
3. A recent SQL/BI associate opening with no start date is an early-career
   lead, labelled "Confirm start date".
4. A repost under a new tracking URL resolves to the existing job.
5. One failed or slow source leaves healthy results visible.

Plus the regressions the brief names: duplicate jobs (requisition / cohort /
location identity), false eligibility (bare refusals stay restricted leads,
school-restricted postings drop out), stale links (transient failures never
downgrade a verified link or claim a fresh verification) and a slow source
blocking the search (relay ordering and deadlines in ``scrape_all``).
"""

import os
import sys
import threading
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

os.environ.setdefault('JOBTRACKER_TEST', '1')
os.environ.setdefault('JOBTRACKER_DISABLE_STARTUP_TASKS', '1')

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402

from backend.app import app, db  # noqa: E402
from backend.models import Job, SearchLog, SearchRun, SourceRun  # noqa: E402
from config.settings import Config  # noqa: E402
from scrapers.job_scraper_manager import JobScraperManager  # noqa: E402
from services import shortlist, verification  # noqa: E402
from services.ranking import apply_to_model, score_job  # noqa: E402

TAG = 'SHORTLIST-TEST-CO'
WORK = ('You will write SQL queries, build ETL pipelines in Python, model data in a '
        'warehouse, and maintain Power BI dashboards and data quality checks. ') * 4


def _now():
    return datetime.now(timezone.utc)


def _scored(title, text, company=TAG, hours=6, **overrides):
    """A Job scored through the real pipeline (score_job + apply_to_model)."""
    fields = dict(
        title=title, company=company, location='Charlotte, NC',
        description=WORK + text, source='greenhouse', job_type='full-time',
        date_posted=_now() - timedelta(hours=hours),
        first_seen=_now() - timedelta(hours=hours), last_seen=_now(),
        application_url=f'https://boards.greenhouse.io/example/jobs/{abs(hash(title + text)) % 10**9}',
        application_url_status='verified', last_verified_at=_now(),
        application_url_checked_at=_now(), source_count=1,
        is_hidden=False, is_expired=False, is_applied=False, is_not_interested=False,
    )
    fields.update(overrides)
    job = Job(**fields)
    job.job_url = job.application_url
    apply_to_model(job, score_job(fields))
    return job


class _DbCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()

    @classmethod
    def tearDownClass(cls):
        db.session.rollback()
        cls.ctx.pop()

    def tearDown(self):
        db.session.rollback()
        Job.query.filter(Job.company.like(f'{TAG}%')).delete(synchronize_session=False)
        db.session.commit()


class CalibrationTests(_DbCase):
    def build(self, *jobs):
        return shortlist.build_shortlist(Job, rows=jobs)

    def picked(self, data):
        return data['new_finds'] + data['known']

    # 1 ----------------------------------------------------------------------
    def test_masters_2027_data_platform_job_ranks_strongly_with_uncertainty(self):
        job = _scored(
            'Data Platform Engineer, New Grad',
            'Open to Master\'s students graduating between December 2026 and June 2027. '
            'Python and SQL required. This is a full-time position.')
        data = self.build(job)
        [item] = self.picked(data)
        self.assertGreaterEqual(item['score'], Config.SHORTLIST_STRONG_SCORE)
        self.assertEqual(item['title_group'], 'A')
        auth = item['work_authorization']
        self.assertEqual(auth['future_sponsorship']['state'], 'unknown')
        self.assertEqual(auth['future_sponsorship']['label'], shortlist.UNKNOWN_ASK)
        self.assertIn('Sponsorship after OPT', item['main_issue'])
        self.assertNotIn(shortlist.CONFIRM_START, item['issues'])

    # 2 ----------------------------------------------------------------------
    def test_explicitly_f1_ineligible_2027_posting_is_excluded(self):
        job = _scored(
            'Data Engineer, New Grad 2027',
            'Open to candidates graduating in May 2027. Candidates on F-1 visas, '
            'including OPT, are not eligible for this role.')
        data = self.build(job)
        listed = (self.picked(data) + data['restricted_leads'] + data['cohort_2027']
                  + data['already_applied'])
        self.assertEqual(listed, [])
        # Shown as a conflict with the posting's words, not silently dropped
        # (user brief 2026-11-30, class 4).
        [conflict] = data['groups']['conflict']
        self.assertEqual(conflict['category'], shortlist.CONFLICT)
        self.assertTrue(any('F-1' in r or 'OPT' in r for r in conflict['category_reasons']))

    def test_future_sponsorship_refusal_is_excluded_not_restricted(self):
        job = _scored('Data Engineer I', 'We will not sponsor now or in the future.')
        data = self.build(job)
        self.assertEqual(self.picked(data) + data['restricted_leads'], [])
        [conflict] = data['groups']['conflict']
        self.assertTrue(any('We will not sponsor' in r for r in conflict['category_reasons']))

    # 3 ----------------------------------------------------------------------
    def test_recent_sql_bi_associate_with_no_start_date_is_an_early_career_lead(self):
        job = _scored('Associate BI Developer', 'This is a full-time position.', hours=10)
        data = self.build(job)
        [item] = self.picked(data)
        self.assertEqual(item['window'], '24h')
        self.assertIn('associate', item['early_career_signals'])
        self.assertIn(shortlist.CONFIRM_START, item['issues'])
        self.assertIn(item['action'], shortlist.ACTIONS)

    # Bare refusal: preserved word for word, kept apart (#40) ------------------
    def test_bare_no_sponsorship_is_a_restricted_lead_quoting_the_posting(self):
        job = _scored('Data Engineer I', 'We do not sponsor visas for this role.')
        data = self.build(job)
        self.assertEqual(self.picked(data), [])
        [lead] = data['restricted_leads']
        self.assertIn('do not sponsor', lead['work_authorization']['future_sponsorship']['evidence'])
        # A bare refusal says nothing about OPT itself.
        self.assertNotEqual(lead['work_authorization']['initial_opt']['state'], 'blocked')

    def test_unclear_sponsorship_mention_is_not_a_restricted_lead(self):
        job = _scored('Data Engineer I', 'Sponsorship is available.')
        self.assertEqual(self.build(job)['restricted_leads'], [])

    def test_posting_open_only_to_another_school_is_excluded(self):
        job = _scored('Associate Data Engineer - Georgia Tech Only',
                      'Open to candidates graduating in May 2027.')
        self.assertEqual(self.build(job)['counts']['excluded'], {'school_restricted': 1})

    def test_internship_and_senior_roles_never_reach_the_list(self):
        intern = _scored('Data Engineering Intern', 'Summer internship.', job_type='internship')
        senior = _scored('Senior Data Engineer', 'Lead our platform.')
        data = self.build(intern, senior)
        self.assertEqual(self.picked(data), [])
        self.assertEqual(data['counts']['excluded'], {'not_full_time': 1, 'senior': 1})

    def test_a_numbered_senior_level_is_excluded(self):
        for title in ('Data Engineer 4 (Python, AWS)', 'Data Analyst III'):
            with self.subTest(title=title):
                data = self.build(_scored(title, 'Full-time.'))
                self.assertEqual(data['counts']['excluded'], {'senior': 1})

    def test_closed_or_generic_links_are_excluded(self):
        dead = _scored('Data Engineer I', 'Full-time.', application_url_status='dead')
        moved = _scored('ETL Developer', 'Full-time.', application_url_status='redirected')
        data = self.build(dead, moved)
        self.assertEqual(data['counts']['excluded'], {'closed': 1, 'link_generic': 1})

    # Windows ------------------------------------------------------------------
    def test_last_24_hours_is_searched_before_widening(self):
        size = 2
        fresh = _scored('Associate SQL Developer', 'Full-time.', hours=5)
        older = [_scored(f'Data Engineer I {i}', 'Full-time. ' * (i + 1), hours=100)
                 for i in range(3)]
        data = shortlist.build_shortlist(Job, rows=[fresh] + older, size=size)
        windows = [e['window'] for e in self.picked(data)]
        self.assertEqual(len(windows), size)
        self.assertIn('24h', windows)

    def test_undated_posting_is_never_presented_as_dated(self):
        job = _scored('Data Engineer I', 'Full-time.', date_posted=None)
        [item] = self.picked(self.build(job))
        self.assertEqual(item['window'], 'undated_7d')
        self.assertIsNone(item['dates']['date_posted'])
        self.assertTrue(item['dates']['posted_label'].startswith('Posting date unknown'))

    def test_relayed_date_is_labelled_as_the_relays(self):
        job = _scored('Data Engineer I', 'Full-time.', date_posted_origin='freehire_posted')
        [item] = self.picked(self.build(job))
        self.assertIn('relayed by Freehire', item['dates']['posted_label'])

    def test_applied_jobs_stay_visible_without_taking_a_slot(self):
        job = _scored('Data Engineer I', 'Full-time.', is_applied=True,
                      application_status='applied')
        data = self.build(job)
        self.assertEqual(self.picked(data), [])
        self.assertEqual(len(data['already_applied']), 1)

    def test_why_never_presents_a_project_skill_as_professional(self):
        job = _scored('Data Engineer I', 'Full-time. Experience with Flask and REST APIs.')
        [item] = self.picked(self.build(job))
        why = item['why']
        if 'Flask' in why:
            self.assertIn('projects', why[why.index('Flask'):])

    def test_shortlist_endpoint_answers_with_its_timestamp(self):
        response = app.test_client().get('/api/shortlist')
        self.assertEqual(response.status_code, 200)
        data = response.get_json()
        for key in ('generated_at', 'as_of', 'new_finds', 'known', 'restricted_leads',
                    'cohort_2027', 'counts', 'refresh_in_progress'):
            self.assertIn(key, data)


class RequisitionDedupeTests(_DbCase):
    def setUp(self):
        self.manager = JobScraperManager(db.session)

    def store(self, **fields):
        base = dict(title='Data Engineer I', company=f'{TAG} Acme', location='Austin, TX',
                    source='greenhouse', job_url='https://boards.greenhouse.io/acme/jobs/111',
                    requisition_id='R-100')
        base.update(fields)
        job = Job(**base)
        db.session.add(job)
        db.session.commit()
        return job

    def find(self, **fields):
        data = dict(title='Data Engineer I', company=f'{TAG} Acme', location='Austin, TX',
                    job_url='https://boards.greenhouse.io/acme/jobs/111')
        data.update(fields)
        return self.manager._job_exists('freehire', data)

    # 4 ----------------------------------------------------------------------
    def test_repost_with_a_new_tracking_url_resolves_to_the_existing_job(self):
        stored = self.store(job_url='https://boards.greenhouse.io/acme/jobs/111?gh_src=a1')
        found = self.find(job_url='https://boards.greenhouse.io/acme/jobs/111?utm_source=x&t=9')
        self.assertEqual(found.id, stored.id)

    def test_same_requisition_on_a_mirror_url_resolves_first(self):
        stored = self.store()
        found = self.find(job_url='https://careers.acme.example/jobs/R-100-data-engineer',
                          requisition_id='R-100', title='Data Engineer I (Platform)')
        self.assertEqual(found.id, stored.id)

    def test_different_requisitions_are_never_fuzzy_merged(self):
        self.store()
        found = self.find(job_url='https://boards.greenhouse.io/acme/jobs/222',
                          requisition_id='R-200')
        self.assertIsNone(found)

    def test_same_requisition_in_a_different_city_stays_distinct(self):
        self.store()
        found = self.find(job_url='https://boards.greenhouse.io/acme/jobs/333',
                          requisition_id='R-100', location='Seattle, WA')
        self.assertIsNone(found)

    def test_a_different_cohort_year_stays_distinct(self):
        self.store(title='Data Engineer New Grad 2026', requisition_id=None,
                   job_url='https://boards.greenhouse.io/acme/jobs/444')
        found = self.find(title='Data Engineer New Grad 2027', requisition_id=None,
                          job_url='https://boards.greenhouse.io/acme/jobs/555')
        self.assertIsNone(found)


def _job_dict(source, n, company=f'{TAG} Feed'):
    return {
        'title': 'Data Engineer I', 'company': f'{company} {source} {n}',
        'location': 'Boston, MA', 'description': WORK,
        'job_url': f'https://boards.greenhouse.io/{source}/jobs/{n}',
        'application_url': f'https://boards.greenhouse.io/{source}/jobs/{n}',
        'external_id': f'{source}-{n}', 'source': source,
        'date_posted': _now() - timedelta(hours=3), 'date_posted_origin': 'feed',
        'job_type': 'full-time',
    }


class _FakeFeed:
    def __init__(self, jobs=None, delay=0.0, error=None):
        self.jobs, self.delay, self.error = jobs or [], delay, error

    def scrape(self, keywords=None, locations=None):
        time.sleep(self.delay)
        if self.error:
            raise self.error
        return list(self.jobs)

    def search_jobs(self, keyword=None, location=None, page=1):
        return self.scrape()


class _FakeAts(_FakeFeed):
    def iter_board_batches(self):
        for i, job in enumerate(self.jobs):
            time.sleep(self.delay)
            yield f'board/{i}', [job]


class ConcurrentDiscoveryTests(_DbCase):
    TRIGGER = 'shortlist-test'

    def setUp(self):
        self.log_floor = db.session.query(db.func.max(SearchLog.id)).scalar() or 0
        # scrape_all ends with a whole-table freshness / lifecycle rebuild
        # (tested on its own). Here it would rewrite other modules' rows in
        # the shared test database.
        for target in ('services.lifecycle.refresh_lifecycle',
                       'services.maintenance.refresh_freshness'):
            patcher = mock.patch(target, return_value={})
            patcher.start()
            self.addCleanup(patcher.stop)

    def tearDown(self):
        db.session.rollback()
        for run in SearchRun.query.filter(SearchRun.trigger == self.TRIGGER).all():
            SourceRun.query.filter_by(search_run_id=run.id).delete()
            db.session.delete(run)
        SearchLog.query.filter(SearchLog.id > self.log_floor).delete(synchronize_session=False)
        db.session.commit()
        super().tearDown()

    def manager(self, scrapers):
        manager = JobScraperManager(db.session, min_match_score=0)
        manager.scrapers.update(scrapers)
        self.order = []
        real = manager._store_batch

        def spy(tally, jobs, *a, **kw):
            self.order.append(tally.source)
            return real(tally, jobs, *a, **kw)
        manager._store_batch = spy
        return manager

    # 5 ----------------------------------------------------------------------
    def test_failed_and_slow_sources_leave_healthy_results_visible(self):
        manager = self.manager({
            'github_newgrad': _FakeFeed([_job_dict('github_newgrad', 1),
                                         _job_dict('github_newgrad', 2)]),
            'remoteok': _FakeFeed(error=requests.exceptions.ConnectionError('refused')),
            'remotive': _FakeFeed([_job_dict('remotive', 1)], delay=3.0),
        })
        started = time.perf_counter()
        with mock.patch.object(Config, 'SOURCE_FETCH_DEADLINE_SECONDS', 1.0):
            results = manager.scrape_all(sources=['github_newgrad', 'remoteok', 'remotive'],
                                         keywords=['data engineer'], locations=['USA'],
                                         trigger=self.TRIGGER)
        elapsed = time.perf_counter() - started
        self.assertLess(elapsed, 2.9, 'the slow source must not hold up the run')
        sources = results['sources']
        self.assertEqual(sources['github_newgrad']['new_jobs'], 2)
        self.assertEqual(sources['remoteok']['status'], 'failed')
        self.assertEqual(sources['remotive']['status'], 'failed')
        self.assertIn('did not finish within', sources['remotive']['message'])
        self.assertEqual(Job.query.filter(Job.company.like(f'{TAG} Feed github_newgrad%')).count(), 2)
        self.assertIsNotNone(results['first_result_seconds'])

    def test_relays_are_stored_only_after_the_employer_boards(self):
        manager = self.manager({
            'ats': _FakeAts([_job_dict('ats', 1), _job_dict('ats', 2)], delay=0.3),
            'freehire': _FakeFeed([_job_dict('freehire', 1)]),
        })
        manager.scrape_all(sources=['freehire', 'ats'], keywords=['data engineer'],
                           locations=['USA'], trigger=self.TRIGGER)
        self.assertEqual(self.order, ['ats', 'ats', 'freehire'])

    def test_employer_boards_are_stored_batch_by_batch(self):
        manager = self.manager({'ats': _FakeAts([_job_dict('ats', n) for n in range(3)])})
        result = manager.scrape_source('ats', ['data engineer'], ['USA'])
        self.assertEqual(self.order, ['ats', 'ats', 'ats'])
        self.assertEqual(result['new_jobs'], 3)
        self.assertIn('fetch_seconds', result)
        self.assertIn('process_seconds', result)


class AtsFanOutTests(unittest.TestCase):
    def test_boards_are_fetched_concurrently_and_deduped(self):
        from scrapers import ats_scraper

        calls, lock = [], threading.Lock()

        class Board:
            def __init__(self):
                self.board_diagnostics = []

            def _reset_diagnostics(self):
                self.board_diagnostics = []

            def fetch_board(self, slug):
                with lock:
                    calls.append(slug)
                time.sleep(0.3)
                self.board_diagnostics.append({'platform': 'greenhouse', 'slug': slug,
                                               'ok': True, 'jobs': 1, 'http_status': 200,
                                               'error': None})
                return [{'title': 'Data Engineer', 'external_id': 'same-id'}]

        boards = [{'platform': 'greenhouse', 'slug': f's{i}'} for i in range(6)]
        scraper = ats_scraper.AtsBoardScraper()
        with mock.patch.object(Config, 'ATS_BOARDS', boards), \
                mock.patch.object(Config, 'WORKDAY_BOARDS', []), \
                mock.patch.object(Config, 'ATS_FETCH_CONCURRENCY', 6), \
                mock.patch.dict(ats_scraper.AtsBoardScraper._BOARD_SCRAPERS,
                                {'greenhouse': Board}), \
                mock.patch.object(ats_scraper, '_workday_known_urls', lambda: {}):
            started = time.perf_counter()
            batches = list(scraper.iter_board_batches())
            elapsed = time.perf_counter() - started
        self.assertEqual(len(calls), 6)
        self.assertLess(elapsed, 1.2, 'six 0.3s boards must not run one after another')
        self.assertEqual(sum(len(jobs) for _, jobs in batches), 1, 'duplicate ids dropped')
        self.assertEqual(len(scraper.board_diagnostics), 6)

    def test_shared_detail_budget_is_never_overspent(self):
        from scrapers.ats_scraper import DetailBudget

        budget, taken = DetailBudget(50), []

        def worker():
            for _ in range(40):
                if budget.take():
                    taken.append(1)
        threads = [threading.Thread(target=worker) for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(len(taken), 50)


class _Http:
    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def get(self, url, **kwargs):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _Response:
    def __init__(self, status, url, text='Apply now'):
        self.status_code, self.url, self.text = status, url, text


URL = 'https://boards.greenhouse.io/acme/jobs/12345'


class LinkVerificationTests(unittest.TestCase):
    def test_a_transient_timeout_is_retried_before_giving_up(self):
        http = _Http(requests.exceptions.Timeout('slow'), _Response(200, URL))
        result = verification.verify_url(URL, session=http, retries=1, backoff=0)
        self.assertEqual(result['url_status'], 'verified')
        self.assertEqual(http.calls, 2)

    def test_a_404_is_not_retried(self):
        http = _Http(_Response(404, URL))
        self.assertEqual(verification.verify_url(URL, session=http, retries=2,
                                                 backoff=0)['url_status'], 'dead')
        self.assertEqual(http.calls, 1)

    def test_a_closed_greenhouse_posting_bouncing_to_the_board_is_not_verified(self):
        board = 'https://boards.greenhouse.io/acme?error=true'
        result = verification.verify_url(URL, session=_Http(_Response(200, board)), retries=0)
        self.assertEqual(result['url_status'], 'redirected')

    def test_bounce_to_the_board_root_drops_the_posting_id(self):
        result = verification.verify_url(
            URL, session=_Http(_Response(200, 'https://boards.greenhouse.io/acme')), retries=0)
        self.assertEqual(result['url_status'], 'redirected')

    def test_transient_failure_keeps_last_known_good_without_claiming_a_fresh_check(self):
        then = _now() - timedelta(days=3)
        job = type('J', (), dict(application_url_status='verified', verification_status='active',
                                 last_verified_at=then, application_url_checked_at=then,
                                 is_expired=False))()
        result = verification.verify_url(
            URL, session=_Http(requests.exceptions.ConnectionError('x'),
                               requests.exceptions.ConnectionError('x')), retries=1, backoff=0)
        verification.apply_verification(job, result)
        self.assertEqual(job.application_url_status, 'verified')
        self.assertEqual(job.last_verified_at, then, 'not freshly verified')
        self.assertGreater(job.application_url_checked_at, then, 'but the attempt is recorded')

    def test_an_unreachable_unverified_link_is_not_stamped_verified(self):
        job = type('J', (), dict(application_url_status='unknown', verification_status=None,
                                 last_verified_at=None, application_url_checked_at=None,
                                 is_expired=False))()
        verification.apply_verification(job, verification.verify_url(
            URL, session=_Http(requests.exceptions.Timeout('x')), retries=0))
        self.assertEqual(job.application_url_status, 'unverified')
        self.assertIsNone(job.last_verified_at)


class IndustryRadarTests(_DbCase):
    def test_one_scan_matches_the_per_industry_aggregate(self):
        from services.analytics import industry_radar
        from services.industry import industry_opportunity

        for i, industry in enumerate(['INSURANCE', 'INSURANCE', 'RETAIL']):
            db.session.add(Job(title=f'Data Engineer {i}', company=f'{TAG} {i}',
                               industry=industry, date_scraped=_now(), is_hidden=False,
                               is_expired=False))
        db.session.commit()
        radar = {row['industry']: row for row in industry_radar(db, Job, limit=100)}
        for industry in ('INSURANCE', 'RETAIL'):
            self.assertEqual(radar[industry], industry_opportunity(db, Job, industry))


if __name__ == '__main__':
    unittest.main()
