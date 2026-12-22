"""Cohort classes, posting changes and the in-run fast lane.

User brief, 2026-11-30. The candidate graduates (M.S. CS) in May 2027 and can
start full-time from June 2027. Each class below is one of the user's cases:

* a May 2027 master's graduate eligible for a June start -> confirmed;
* a later 2027 cohort stays visible with its actual start date; a mandatory
  start before June is a conflict;
* a 2027 role with no start date -> likely, start "unknown";
* an applied requisition renamed to "(December 2026 Grads)" stays one record
  with the application intact and raises a conflict alert on Today;
* two requisitions with the same title stay two records;
* generic "no sponsorship" flags sponsorship and leaves OPT / STEM OPT
  unknown; an explicit OPT exclusion is a quoted conflict;
* U.S. remote with a state restriction or an office commute shows it, and
  Maine eligibility is "unknown" when not stated;
* a link-check timeout after a successful check keeps the verification and
  its original timestamp.
"""

import json
import os
import sys
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

os.environ.setdefault('JOBTRACKER_TEST', '1')
os.environ.setdefault('JOBTRACKER_DISABLE_STARTUP_TASKS', '1')

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app import app, db  # noqa: E402
from backend.models import (Application, ApplicationEvent, Job, JobChange,  # noqa: E402
                            SearchLog, SearchRun, SourceRun)
from scrapers.job_scraper_manager import JobScraperManager  # noqa: E402
from services import posting_facts, shortlist, verification  # noqa: E402
from services.ranking import apply_to_model, score_job  # noqa: E402

TAG = 'COHORT-TEST-CO'
WORK = ('You will write SQL and T-SQL against SQL Server, build SSIS / ETL pipelines in '
        'Python, run data validation checks, model relational data and maintain Power BI '
        'dashboards. This is a full-time position. ') * 3


def _now():
    return datetime.now(timezone.utc)


def _scored(title, text, company=TAG, hours=6, **overrides):
    fields = dict(
        title=title, company=company, location='Columbus, OH',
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
        ids = [j.id for j in Job.query.filter(Job.company.like(f'{TAG}%')).all()]
        if ids:
            app_ids = [a.id for a in Application.query.filter(Application.job_id.in_(ids)).all()]
            if app_ids:
                ApplicationEvent.query.filter(ApplicationEvent.application_id.in_(app_ids)).delete(
                    synchronize_session=False)
            Application.query.filter(Application.job_id.in_(ids)).delete(synchronize_session=False)
            JobChange.query.filter(JobChange.job_id.in_(ids)).delete(synchronize_session=False)
        Job.query.filter(Job.company.like(f'{TAG}%')).delete(synchronize_session=False)
        db.session.commit()

    def build(self, *jobs):
        return shortlist.build_shortlist(Job, rows=jobs)

    @staticmethod
    def only(items):
        assert len(items) == 1, f'expected one item, got {len(items)}'
        return items[0]


# ---------------------------------------------------------------------------
# Cohort classes
# ---------------------------------------------------------------------------

class CohortClassTests(_DbCase):
    def test_may_2027_masters_graduate_with_a_june_start_is_confirmed(self):
        job = _scored('Data Engineer, New Grad',
                      "Open to Bachelor's or Master's students graduating between December 2026 "
                      'and June 2027. Start dates in June or July 2027.')
        item = self.only(self.build(job)['groups']['confirmed'])
        self.assertEqual(item['category'], shortlist.CONFIRMED)
        self.assertEqual(item['timing']['graduation']['state'], 'includes')
        self.assertIn('December 2026', item['timing']['graduation']['evidence'])
        self.assertEqual(item['timing']['june'], 'supported')
        self.assertIn('June 2027 start supported', item['timing']['start_label'])
        self.assertEqual(item['degree_fit']['state'], 'fits')
        self.assertEqual(item['apply_link_kind'], 'employer')

    def test_confirmed_without_a_start_window_says_start_unknown(self):
        job = _scored('Data Analyst', "Master's students graduating in Spring 2027 are eligible.")
        item = self.only(self.build(job)['groups']['confirmed'])
        self.assertEqual(item['timing']['june'], 'unknown')
        self.assertTrue(item['timing']['start_label'].startswith('June 2027 start unconfirmed'))

    def test_confirmed_match_stays_visible_after_the_recent_window(self):
        job = _scored('Analytics Engineer',
                      "Master's graduates of Spring 2027 welcome; graduating May 2027.", hours=24 * 30)
        data = self.build(job)
        item = self.only(data['groups']['confirmed'])
        self.assertIsNone(item['window'])
        self.assertIn(item, data['cohort_2027'])

    def test_later_2027_cohort_stays_visible_with_its_actual_start(self):
        job = _scored('Software Engineer, Data Platform - University Graduate',
                      'For candidates graduating in December 2027. Start date: January 2028. '
                      'You will build data pipelines, data infrastructure and REST APIs.')
        item = self.only(self.build(job)['groups']['likely'])
        self.assertEqual(item['timing']['graduation']['state'], 'later')
        self.assertEqual(item['timing']['june'], 'supported')
        self.assertIn('January 2028', item['timing']['start_label'])

    def test_a_mandatory_start_before_june_is_a_conflict(self):
        job = _scored('Data Engineer - 2027 New Grad',
                      'Candidates must be able to start by January 2027.')
        data = self.build(job)
        self.assertEqual(data['groups']['confirmed'] + data['groups']['likely'], [])
        item = self.only(data['groups']['conflict'])
        self.assertEqual(item['timing']['june'], 'conflict')
        self.assertTrue(any('before your earliest start' in r for r in item['category_reasons']))
        self.assertEqual(job.eligibility()['checks']['timing']['status'], 'fail')

    def test_a_2027_role_with_no_start_date_is_likely_with_start_unknown(self):
        job = _scored('Data Engineer, 2027 New Grad', 'Join our 2027 new grad class.')
        item = self.only(self.build(job)['groups']['likely'])
        self.assertEqual(item['category'], shortlist.LIKELY)
        self.assertEqual(item['timing']['june'], 'unknown')
        self.assertTrue(item['timing']['start_label'].startswith('June 2027 start unconfirmed'))

    def test_december_2026_graduates_only_is_a_conflict(self):
        job = _scored('Associate Data Engineer (December 2026 Grads)', '')
        item = self.only(self.build(job)['groups']['conflict'])
        self.assertTrue(any('closes before your May 2027 graduation' in r
                            for r in item['category_reasons']))

    def test_early_career_lead_needs_skills_and_requirements_not_just_a_title(self):
        lead = _scored('Associate Data Engineer', 'Requires 1+ years of experience.')
        stretch = _scored('Associate Data Engineer II', 'Requires 5+ years of experience in SQL.')
        data = self.build(lead, stretch)
        item = self.only(data['groups']['early_career'])
        self.assertEqual(item['id'], lead.id)
        self.assertIn('Python', item['core_skills'])
        self.assertTrue(any('Early-career signal' in r for r in item['category_reasons']))

    def test_eligibility_is_decided_before_fit_and_freshness(self):
        conflict = _scored('Data Engineer - 2027 New Grad',
                           'Must start by January 2027.', hours=1)
        confirmed = _scored('Data Engineer, New Grad',
                            "Master's students graduating in May 2027.", hours=150)
        data = self.build(conflict, confirmed)
        self.assertEqual([e['id'] for e in data['new_finds'] + data['known']], [confirmed.id])


# ---------------------------------------------------------------------------
# Work authorization and location
# ---------------------------------------------------------------------------

class AuthorizationAndLocationTests(_DbCase):
    def test_generic_no_sponsorship_flags_sponsorship_and_leaves_opt_unknown(self):
        job = _scored('Data Engineer I', 'We do not sponsor visas for this role.')
        lead = self.only(self.build(job)['restricted_leads'])
        auth = lead['work_authorization']
        self.assertEqual(auth['future_sponsorship']['state'], 'not_offered')
        self.assertIn('We do not sponsor visas', auth['future_sponsorship']['evidence'])
        self.assertEqual(auth['initial_opt']['state'], 'unknown')
        self.assertEqual(auth['stem_opt']['state'], 'unknown')

    def test_explicit_opt_exclusion_is_a_quoted_conflict(self):
        job = _scored('Data Engineer, New Grad',
                      "Master's students graduating in May 2027. We cannot accept candidates on "
                      'OPT or CPT for this role.')
        item = self.only(self.build(job)['groups']['conflict'])
        self.assertEqual(item['work_authorization']['initial_opt']['state'], 'blocked')
        self.assertIn('cannot accept candidates on OPT',
                      item['work_authorization']['initial_opt']['evidence'])

    def test_silence_never_reads_as_sponsorship_even_with_employer_history(self):
        job = _scored('Data Engineer I', '', h1b_lca_count=250)
        item = self.build(job)['groups']['early_career'][0]
        self.assertEqual(item['work_authorization']['future_sponsorship']['state'], 'unknown')
        self.assertTrue(item['work_authorization']['secondary_signals'])
        plain = _scored('Data Engineer I', ' ')
        same = self.build(plain)['groups']['early_career'][0]
        self.assertEqual(item['components']['authorization'], same['components']['authorization'])

    def test_us_remote_with_a_state_restriction(self):
        job = _scored('Associate Data Engineer',
                      'This is a remote position. Candidates must reside in one of the following '
                      'states: NC, OH, PA, Georgia.', location='Remote - US')
        item = self.build(job)['groups']['early_career'][0]
        arrangement = item['arrangement']
        self.assertEqual(arrangement['type'], 'remote')
        self.assertIn('Limited to GA, NC, OH, PA', arrangement['restrictions'])
        self.assertEqual(arrangement['maine'], 'not_eligible')
        self.assertIn('must reside', arrangement['evidence'])

    def test_us_remote_without_a_state_list_leaves_maine_unknown(self):
        job = _scored('Associate Data Engineer', 'This is a fully remote role.',
                      location='Remote - US')
        arrangement = self.build(job)['groups']['early_career'][0]['arrangement']
        self.assertEqual(arrangement['maine'], 'unknown')
        self.assertIn('unknown', arrangement['maine_label'])

    def test_office_commuting_requirement_is_shown(self):
        job = _scored('Associate Data Engineer',
                      'Hybrid: you will work 3 days per week in our Pittsburgh office.',
                      location='Pittsburgh, PA')
        arrangement = self.build(job)['groups']['early_career'][0]['arrangement']
        self.assertEqual(arrangement['type'], 'hybrid')
        self.assertIn('Office attendance / commuting required', arrangement['restrictions'])
        self.assertIn('3 days per week', arrangement['commute_evidence'])


# ---------------------------------------------------------------------------
# Identity, material changes and application history
# ---------------------------------------------------------------------------

def _listing(**overrides):
    data = {
        'title': 'Associate Data Engineer', 'company': f'{TAG} Acme',
        'location': 'Columbus, OH', 'description': WORK,
        'job_url': 'https://boards.greenhouse.io/acme/jobs/7001',
        'application_url': 'https://boards.greenhouse.io/acme/jobs/7001',
        'external_id': 'gh-7001', 'requisition_id': 'REQ-7001', 'source': 'greenhouse',
        'date_posted': _now() - timedelta(days=3), 'date_posted_origin': 'greenhouse_first_published',
        'job_type': 'full-time',
    }
    data.update(overrides)
    return data


class ChangeTrackingTests(_DbCase):
    def setUp(self):
        self.manager = JobScraperManager(db.session, min_match_score=0)
        self.log_floor = db.session.query(db.func.max(SearchLog.id)).scalar() or 0

    def tearDown(self):
        db.session.rollback()
        SearchLog.query.filter(SearchLog.id > self.log_floor).delete(synchronize_session=False)
        db.session.commit()
        super().tearDown()

    def store(self, listing):
        tally = self.manager._begin_source('greenhouse', ['data engineer'])
        self.manager._store_batch(tally, [listing])
        return tally

    def apply_to(self, job):
        application = Application(job_id=job.id, company=job.company, role=job.title,
                                  status='APPLIED', date_applied=_now() - timedelta(days=1),
                                  notes='Referred by Sam; follow up Friday.')
        db.session.add(application)
        db.session.flush()
        db.session.add(ApplicationEvent(application_id=application.id, event_type='status_change',
                                        from_status='NEW', to_status='APPLIED'))
        job.is_applied = True
        job.application_status = 'applied'
        db.session.commit()
        return application

    def test_applied_requisition_renamed_to_december_2026_grads(self):
        self.store(_listing())
        job = Job.query.filter_by(company=f'{TAG} Acme').one()
        first_seen = job.first_seen
        application = self.apply_to(job)

        self.store(_listing(title='Associate Data Engineer (December 2026 Grads)'))

        rows = Job.query.filter_by(company=f'{TAG} Acme').all()
        self.assertEqual(len(rows), 1, 'one requisition, one record')
        job = rows[0]
        self.assertEqual(job.title, 'Associate Data Engineer (December 2026 Grads)')
        self.assertEqual(job.first_seen, first_seen, 'a rename is not a new find')
        self.assertIsNotNone(job.last_material_change_at)

        # The application survives untouched; the change is only appended.
        application = db.session.get(Application, application.id)
        self.assertEqual(application.status, 'APPLIED')
        self.assertEqual(application.notes, 'Referred by Sam; follow up Friday.')
        events = ApplicationEvent.query.filter_by(application_id=application.id).all()
        self.assertEqual([e.event_type for e in events], ['status_change', 'posting_change'])
        self.assertEqual(events[1].from_status, 'APPLIED')
        self.assertEqual(events[1].to_status, 'APPLIED')

        change = JobChange.query.filter_by(job_id=job.id, field='title').one()
        self.assertEqual(change.old_value, 'Associate Data Engineer')
        self.assertTrue(change.affects_application)
        self.assertIn('December 2026', change.conflict)

        # Today: the alert is visible and the applied job is flagged.
        data = shortlist.build_shortlist(Job, rows=[job])
        alert = next(a for a in data['change_alerts'] if a['job_id'] == job.id)
        self.assertIn('December 2026', alert['conflict'])
        applied = self.only(data['already_applied'])
        self.assertEqual(applied['category'], shortlist.CONFLICT)
        self.assertTrue(applied['changes'])

        response = app.test_client().post(f'/api/changes/{change.id}/ack')
        self.assertEqual(response.status_code, 200)
        data = shortlist.build_shortlist(Job, rows=[job])
        self.assertFalse(any(a['id'] == change.id for a in data['change_alerts']))
        self.assertTrue(JobChange.query.filter_by(id=change.id).one().acknowledged_at)

    def test_separate_requisitions_with_the_same_title_stay_separate(self):
        self.store(_listing())
        self.store(_listing(job_url='https://boards.greenhouse.io/acme/jobs/7002',
                            application_url='https://boards.greenhouse.io/acme/jobs/7002',
                            external_id='gh-7002', requisition_id='REQ-7002'))
        rows = Job.query.filter_by(company=f'{TAG} Acme').all()
        self.assertEqual(sorted(r.requisition_id for r in rows), ['REQ-7001', 'REQ-7002'])
        self.assertEqual(JobChange.query.filter(JobChange.job_id.in_([r.id for r in rows])).count(), 0)

    def test_a_shared_requisition_id_does_not_merge_different_postings(self):
        # Measured live 2026-11-30: one employer's Greenhouse board reused a
        # requisition id for an analyst and an engineer posting.
        self.store(_listing(title='Operations Insights, Business Partner Analyst'))
        self.store(_listing(title='Software Engineer', external_id='gh-7999',
                            job_url='https://boards.greenhouse.io/acme/jobs/7999',
                            application_url='https://boards.greenhouse.io/acme/jobs/7999'))
        titles = sorted(j.title for j in Job.query.filter_by(company=f'{TAG} Acme').all())
        self.assertEqual(titles, ['Operations Insights, Business Partner Analyst',
                                  'Software Engineer'])
        self.assertEqual(JobChange.query.join(Job, Job.id == JobChange.job_id)
                         .filter(Job.company == f'{TAG} Acme').count(), 0)

    def test_location_reformatting_or_a_summary_is_not_a_change(self):
        from services.changes import location_changed
        self.assertFalse(location_changed('Duncan, South Carolina, United States', 'Duncan, SC'))
        self.assertFalse(location_changed('McLean, VA; Richmond, VA', '2 Locations'))
        self.assertTrue(location_changed('Columbus, OH', 'Atlanta, GA'))

    def test_live_location_noise_is_not_a_change(self):
        """Live 2026-11-30: six of 13 recorded changes were these."""
        from services.changes import location_changed
        self.assertFalse(location_changed('CO - Centennial (Hybrid)', 'CO - Centennial'))
        self.assertFalse(location_changed('Columbus Campus (Hybrid)', 'Columbus Campus'))
        self.assertFalse(location_changed('Atlanta, GA', 'STORE SUPPORT CENTER, ATLANTA - 9090'))
        # Still changes: another state, another city, a site added.
        self.assertTrue(location_changed('Columbus, OH', 'Columbus, GA'))
        self.assertTrue(location_changed('CO - Centennial (Hybrid)', 'AZ - Phoenix'))
        self.assertTrue(location_changed('Atlanta, GA', 'Atlanta, GA; New York, NY'))

    def test_a_date_change_alone_is_not_a_change_or_a_new_find(self):
        self.store(_listing())
        job = Job.query.filter_by(company=f'{TAG} Acme').one()
        first_seen = job.first_seen
        self.store(_listing(date_posted=_now() - timedelta(hours=2)))
        job = Job.query.filter_by(company=f'{TAG} Acme').one()
        self.assertEqual(job.first_seen, first_seen)
        self.assertIsNone(job.last_material_change_at)
        self.assertEqual(JobChange.query.filter_by(job_id=job.id).count(), 0)

    def test_a_relay_copy_with_another_title_never_renames_the_employer_row(self):
        self.store(_listing())
        self.manager._store_batch(self.manager._begin_source('freehire', ['x']), [_listing(
            title='Associate Data Engineer - Remote OK', source='freehire', external_id='fh-1',
            date_posted_origin='freehire_posted')])
        job = Job.query.filter_by(company=f'{TAG} Acme').one()
        self.assertEqual(job.title, 'Associate Data Engineer')


# ---------------------------------------------------------------------------
# Link checks: a timeout after a good check keeps it
# ---------------------------------------------------------------------------

class TimeoutAfterVerificationTests(_DbCase):
    def test_timeout_keeps_the_verification_and_its_original_timestamp(self):
        import requests

        verified_at = _now() - timedelta(days=1)
        job = _scored('Associate Data Engineer', '', last_verified_at=verified_at)
        db.session.add(job)
        db.session.commit()

        class Http:
            def get(self, *a, **kw):
                raise requests.exceptions.Timeout('read timed out')

        result = verification.verify_url(job.application_url, session=Http(), retries=1, backoff=0)
        self.assertEqual(result['verification_status'], verification.UNREACHABLE)
        manager = JobScraperManager(db.session)
        hit = manager._apply_inrun_check(job.id, result)
        job = db.session.get(Job, job.id)
        self.assertTrue(hit['verified'])
        self.assertEqual(job.application_url_status, 'verified')
        stored = job.last_verified_at
        stored = stored if stored.tzinfo else stored.replace(tzinfo=timezone.utc)
        self.assertEqual(stored, verified_at, 'the original verification time is kept')
        self.assertTrue(self.build(job)['groups']['early_career'])


# ---------------------------------------------------------------------------
# The fast lane: verified shortlist matches appear during the run
# ---------------------------------------------------------------------------

class _FakeAts:
    """Fast boards, the milestone, then a slow Workday tenant."""

    def __init__(self, fast, slow, slow_delay):
        self.fast, self.slow, self.slow_delay = fast, slow, slow_delay

    def iter_board_batches(self):
        from scrapers.ats_scraper import FAST_BOARDS_DONE
        yield 'greenhouse/fast', self.fast
        yield FAST_BOARDS_DONE, []
        time.sleep(self.slow_delay)
        yield 'workday/slow', self.slow

    def search_jobs(self, *a, **kw):
        return []


class _FakeRelay:
    def __init__(self, jobs):
        self.jobs = jobs

    def scrape(self, keywords=None, locations=None):
        return list(self.jobs)


class FastLaneTests(_DbCase):
    TRIGGER = 'cohort-test'

    def setUp(self):
        self.log_floor = db.session.query(db.func.max(SearchLog.id)).scalar() or 0
        for target in ('services.lifecycle.refresh_lifecycle',
                       'services.maintenance.refresh_freshness'):
            patcher = mock.patch(target, return_value={})
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = mock.patch('services.verification.verify_url', side_effect=self.fake_verify)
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

    @staticmethod
    def fake_verify(url, **kwargs):
        time.sleep(0.05)
        return {'url_status': 'verified', 'verification_status': 'active',
                'http_status': 200, 'final_url': url, 'detail': 'HTTP 200'}

    def test_a_verified_match_is_recorded_before_the_slow_tenant_finishes(self):
        fast = [_listing(external_id='gh-8001', requisition_id='REQ-8001',
                         job_url='https://boards.greenhouse.io/acme/jobs/8001',
                         application_url='https://boards.greenhouse.io/acme/jobs/8001',
                         title='Data Engineer, New Grad',
                         description=WORK + "Master's students graduating in May 2027.")]
        slow = [_listing(external_id='wd-1', requisition_id='REQ-9', title='Data Analyst I',
                         company=f'{TAG} Slow',
                         job_url='https://slow.wd1.myworkdayjobs.com/x/job/1',
                         application_url='https://slow.wd1.myworkdayjobs.com/x/job/1')]
        relay = [_listing(external_id='fh-9', source='freehire', company=f'{TAG} Relay',
                          job_url='https://relay.example/jobs/9',
                          application_url='https://relay.example/jobs/9',
                          requisition_id=None, date_posted_origin='freehire_posted')]
        manager = JobScraperManager(db.session, min_match_score=0)
        manager.scrapers.update({'ats': _FakeAts(fast, slow, slow_delay=1.5),
                                 'freehire': _FakeRelay(relay)})
        stored = []
        real = manager._store_batch

        def spy(tally, jobs, *a, **kw):
            stored.append((tally.source, time.perf_counter()))
            return real(tally, jobs, *a, **kw)
        manager._store_batch = spy
        started = time.perf_counter()
        results = manager.scrape_all(sources=['ats', 'freehire'], keywords=['data engineer'],
                                     locations=['USA'], trigger=self.TRIGGER)
        self.assertIsNotNone(results['first_shortlist_seconds'])
        self.assertLess(results['first_shortlist_seconds'], 1.5,
                        'verified match recorded before the slow tenant returned')
        self.assertIn('Data Engineer, New Grad', results['first_shortlist_job'])
        relay_at = next(t for s, t in stored if s == 'freehire') - started
        self.assertLess(relay_at, 1.5, 'the relay was released when the fast boards finished')
        self.assertEqual(results['coverage']['failed'], [])
        run = SearchRun.query.filter_by(trigger=self.TRIGGER).one()
        self.assertEqual(run.first_shortlist_seconds, results['first_shortlist_seconds'])
        job = Job.query.filter_by(external_id='gh-8001').one()
        self.assertEqual(job.application_url_status, 'verified')


class FreehireRelayLinkTests(unittest.TestCase):
    """Freehire's API stopped returning the employer URL (measured
    2026-11-30: 274 of 308 rows). Its own redirect is stored as a labelled
    relay link, and the link checker never fetches it."""

    def item(self, **overrides):
        item = {
            'public_slug': 'data-engineer-acme-abc123', 'source': 'ashby',
            'external_id': 'acme:8089a3c4', 'url': '',
            'apply_url': 'https://freehire.me/api/v1/go/data-engineer-acme-abc123?src=web',
            'title': 'Data Engineer', 'company': 'Acme', 'location': 'Columbus, OH',
            'description': '<p>Build pipelines.</p>', 'countries': ['us'],
            'posted_at': None, 'created_at': '2026-11-28T06:11:04Z', 'closed_at': None,
            'enrichment': {'employment_type': 'full_time'},
        }
        item.update(overrides)
        return item

    def test_go_link_is_stored_as_a_relay_link_without_its_tracking_tag(self):
        from scrapers.freehire_scraper import FreehireScraper
        from services.shortlist import is_relay_link

        scraper = FreehireScraper()
        job = scraper.parse_job_listing(self.item())
        self.assertIsNotNone(job)
        self.assertEqual(job['application_url'],
                         'https://freehire.me/api/v1/go/data-engineer-acme-abc123')
        self.assertEqual(job['source_upstream_id'], 'acme:8089a3c4')
        self.assertTrue(is_relay_link(Job(application_url=job['application_url'])))
        self.assertEqual(scraper.relay_links, 1)

    def test_no_link_at_all_is_still_rejected(self):
        from scrapers.freehire_scraper import FreehireScraper
        scraper = FreehireScraper()
        self.assertIsNone(scraper.parse_job_listing(self.item(apply_url='')))
        self.assertIsNone(scraper.parse_job_listing(
            self.item(apply_url='https://elsewhere.example/apply/1')))

    def test_the_relay_redirect_is_never_fetched(self):
        class Http:
            calls = 0

            def get(self, *a, **kw):
                Http.calls += 1
                raise AssertionError('must not fetch')

        result = verification.verify_url('https://freehire.me/api/v1/go/x-1', session=Http())
        self.assertEqual(result['url_status'], 'unverified')
        self.assertEqual(Http.calls, 0)

    def test_a_source_that_stores_nothing_because_of_a_format_change_is_failed(self):
        from scrapers.freehire_scraper import FreehireScraper
        scraper = FreehireScraper()
        scraper.listings_seen, scraper.skipped_malformed = 308, 274
        scraper.skipped_aggregator = 34
        self.assertIn('no employer link', scraper.failure_message())


class ShortlistProgressTests(_DbCase):
    def test_running_refresh_progress_reaches_the_shortlist_payload(self):
        """Live 2026-11-30: the counters sit under the snapshot's ``progress``
        and the endpoint read the top level, so Today said "0/? sources"
        through a whole run."""
        from backend import scrape_state
        scrape_state.begin('manual', sources=['github_newgrad', 'ats'])
        try:
            scrape_state.update_progress({
                'current_source': 'ats', 'sources_done': ['github_newgrad'],
                'total_new_jobs': 11, 'links_verified_in_run': 3,
                'shortlist_matches_in_run': 1, 'failed_sources': ['foorilla'],
                'message': 'Finished github_newgrad'})
            data = app.test_client().get('/api/shortlist').get_json()
        finally:
            scrape_state.finish(message='done')
        progress = data['refresh_progress']
        self.assertTrue(data['refresh_in_progress'])
        self.assertEqual(progress['sources_done'], ['github_newgrad'])
        self.assertEqual(progress['sources_total'], 2)
        self.assertEqual(progress['total_new_jobs'], 11)
        self.assertEqual(progress['links_verified_in_run'], 3)
        self.assertEqual(progress['shortlist_matches_in_run'], 1)
        self.assertEqual(progress['failed_sources'], ['foorilla'])
        self.assertEqual(progress['message'], 'Finished github_newgrad')


class FailedSourceStatusTests(_DbCase):
    def test_every_page_403_is_failed_not_empty(self):
        """Live 2026-11-30: The Muse answered 403 to all 32 pages and the run
        reported it "empty". A scraper without health_summary() lost its
        failure message on the way to the run record."""
        from scrapers.themuse_scraper import TheMuseScraper

        class Forbidden:
            status_code = 403

        manager = JobScraperManager(db.session)
        scraper = TheMuseScraper()
        manager.scrapers['themuse'] = scraper
        with mock.patch.object(scraper, 'safe_get', return_value=Forbidden()), \
                mock.patch('time.sleep'):
            scraper.search_jobs()
        tally = manager._begin_source('themuse', ['x'])
        result = manager._source_result(tally)
        self.assertEqual(result['status'], 'failed')
        self.assertIn('all 32 API pages failed (HTTP 403)', result['message'])
        db.session.delete(tally.log)
        db.session.commit()


class FactsExtractionTests(unittest.TestCase):
    def test_be_and_ms_as_words_are_not_degrees(self):
        facts = posting_facts.extract('Data Engineer', 'Candidates must be authorized to work.')
        self.assertIsNone(facts['degree'])

    def test_title_cohort_is_read(self):
        facts = posting_facts.extract('Associate Data Engineer (December 2026 Grads)', '')
        self.assertEqual(facts['cohort']['label'], 'December 2026 Grads')
        fit = posting_facts.graduation_fit(facts, (2027, 5))
        self.assertEqual(fit[0], 'earlier')


if __name__ == '__main__':
    unittest.main()
