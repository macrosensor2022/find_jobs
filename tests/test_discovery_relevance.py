"""Discovery and relevance improvements, 2026-10-28.

Each case pins a defect found in real postings that day, or a contract the new
code must keep: refusal wording that read as "unclear", a "less than one
year" read as a requirement, an off-target term inside a target title, hub
metros scored like any other state, Greenhouse's update time stored as the
posting date, Workday and Oracle career sites nothing could read, and the
filters that make the verdicts usable.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import Config  # noqa: E402
from services import eligibility, enrichment, lifecycle  # noqa: E402
from services.experience import analyze_experience  # noqa: E402
from services.location_pref import hub_metro, score_location  # noqa: E402
from services.role_classifier import classify_role  # noqa: E402
from services.sponsorship import assess_sponsorship  # noqa: E402


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f'HTTP {self.status_code}')


class FakeSession:
    """Routes by URL substring (first match wins); records every request."""

    def __init__(self, routes):
        self.routes = routes
        self.requested = []

    def post(self, url, **kwargs):
        self.requested.append(('POST', url, kwargs.get('json')))
        return self._route(url)

    def get(self, url, **kwargs):
        self.requested.append(('GET', url, None))
        return self._route(url)

    def _route(self, url):
        for fragment, response in self.routes.items():
            if fragment in url:
                return response(url) if callable(response) else response
        return FakeResponse(404)


# ---------------------------------------------------------------------------
# Work authorization wording
# ---------------------------------------------------------------------------
class RefusalWordingTests(unittest.TestCase):
    HARD = {
        'Tyson Foods': 'Not eligible for immigration/work authorization support now or in the future.',
        'University of Tennessee': (
            'Applicants must be legally authorized to work in the United States on a '
            'full-time basis without need now or in the future for sponsorship for '
            'employment-based visa status.'),
        'University of Maine System': (
            'We are unable to consider applicants who require visa sponsorship or OPT '
            'extensions at any point.'),
        'CSAA': (
            'CSAA does not provide visa sponsorship for this role. Please do not apply for '
            'this role if at any time (now or in the future) you will need immigration '
            'support (i.e., H-1B, TN, STEM OPT Training Plans, etc.).'),
    }

    def test_future_scoped_refusals_are_hard_blocks(self):
        for employer, text in self.HARD.items():
            with self.subTest(employer=employer):
                auth = assess_sponsorship('Data Engineer I', text)
                self.assertEqual(auth['status'], 'red', auth['reason'])
                self.assertEqual(eligibility.assess_authorization(auth)['status'],
                                 eligibility.FAIL)

    def test_opt_named_in_a_refusal_fails_the_opt_check(self):
        check = eligibility.assess_opt(self.HARD['University of Maine System'])
        self.assertEqual(check['status'], eligibility.FAIL)

    def test_hedged_and_bare_wording_stays_a_question(self):
        cases = {
            # "may affect" is a warning, not a refusal.
            'Texas A&M': ('Accordingly, if you will now or in the future require sponsorship '
                          'for employment visa status this moratorium may affect our ability '
                          'to employ you should you be selected as the final candidate.'),
            'Cisco': ('Able to legally live and work in the country for which you are '
                      'applying, without visa support or sponsorship.'),
            'Penn State': 'Penn State does not sponsor or take over sponsorship of a staff employment Visa.',
            'HNTB': 'Visa sponsorship is not available for this position.',
        }
        for employer, text in cases.items():
            with self.subTest(employer=employer):
                auth = assess_sponsorship('Data Analyst I', text)
                self.assertEqual(auth['status'], 'yellow', auth['reason'])
        cisco = assess_sponsorship('Data Science Analyst I', cases['Cisco'])
        self.assertTrue(cisco['reason'].startswith('Requires authorization without sponsorship'))

    def test_explicit_offer_is_still_green(self):
        auth = assess_sponsorship('AI Platform Engineer',
                                  'Visa Sponsorship is provided for this role.')
        self.assertEqual(auth['status'], 'green')


# ---------------------------------------------------------------------------
# Experience and role classification
# ---------------------------------------------------------------------------
class ExperienceCeilingTests(unittest.TestCase):
    def test_less_than_one_year_requires_nothing(self):
        exp = analyze_experience('Data Engineer I',
                                 'Experience: Less than one year of relevant or practical experience.')
        self.assertEqual(exp['required_years'], 0.0)

    def test_up_to_is_a_ceiling(self):
        exp = analyze_experience('Analyst', 'Up to 2 years of experience preferred.')
        self.assertEqual(exp['preferred_years'], 0.0)

    def test_in_lieu_of_a_degree_is_a_substitute_not_a_requirement(self):
        exp = analyze_experience('Data Analyst I', (
            "What You'll Need: Bachelor's degree in data science, statistics, computer "
            'science, or information systems, or In lieu of education, 4 years of relevant '
            'experience.'))
        self.assertIsNone(exp['required_years'])

    def test_a_floor_is_still_a_floor(self):
        exp = analyze_experience('Data Engineer', 'Requires 1+ years of experience.')
        self.assertEqual(exp['required_years'], 1.0)


class RoleTitleTests(unittest.TestCase):
    def test_target_title_containing_an_off_target_term_is_kept(self):
        role = classify_role('Data Quality Engineer')
        self.assertFalse(role['avoid'])
        self.assertEqual(role['tier'], 1)

    def test_the_off_target_term_alone_is_still_off_target(self):
        self.assertTrue(classify_role('Quality Engineer')['avoid'])
        self.assertTrue(classify_role('Solutions Engineer')['avoid'])

    def test_higher_ed_titles_have_a_family(self):
        for title in ('Institutional Research Analyst', 'Research Data Analyst I'):
            with self.subTest(title=title):
                role = classify_role(title)
                self.assertEqual(role['tier'], 1)
        self.assertEqual(classify_role('Software Applications Developer I')['tier'], 2)

    def test_new_titles_are_searched(self):
        from config import careers
        queries = [q.lower() for q in careers.all_query_variants()]
        for title in ('research data analyst', 'institutional research analyst',
                      'applications developer', 'data warehouse developer'):
            self.assertIn(title, queries)


# ---------------------------------------------------------------------------
# Location strategy
# ---------------------------------------------------------------------------
class LocationStrategyTests(unittest.TestCase):
    def test_nine_priority_states_are_preferred(self):
        for state in ('NC', 'OH', 'MN', 'WI', 'PA', 'IN', 'MO', 'GA', 'MI'):
            with self.subTest(state=state):
                self.assertEqual(score_location(f'Somewhere, {state}', '', state=state)['score'], 100.0)
        self.assertEqual(score_location('Portland, ME', '', state='ME')['score'], 70.0)

    def test_hub_metros_score_below_an_ordinary_state(self):
        ordinary = score_location('Houston, TX', '', state='TX')['score']
        for loc, state in (('New York, NY', 'NY'), ('Austin, TX', 'TX'), ('Chicago, IL', 'IL'),
                           ('San Francisco, CA', 'CA'), ('Seattle, WA', 'WA'),
                           ('Boston, MA', 'MA'), ('Dallas, TX', 'TX'), ('Los Angeles, CA', 'CA')):
            with self.subTest(loc=loc):
                result = score_location(loc, '', state=state)
                self.assertLess(result['score'], ordinary)
                self.assertTrue(any('hub market' in r for r in result['risks']))

    def test_hub_penalty_never_hard_blocks(self):
        # Deprioritised, not hidden (AGENTS.md #28).
        self.assertGreater(Config.DEPRIORITIZED_METRO_SCORE, Config.LOCATION_BLOCK_MAX)

    def test_remote_and_preferred_states_are_never_penalised(self):
        self.assertEqual(score_location('Remote - US', '', is_remote=True)['score'], 92.0)
        multi = score_location('Pittsburgh, PA; New York, NY', '', state='PA')
        self.assertEqual(multi['score'], 100.0)

    def test_city_names_are_not_hubs_by_state(self):
        self.assertIsNone(hub_metro('Rochester, NY'))
        self.assertIsNone(hub_metro('Houston, TX'))
        self.assertEqual(hub_metro('Manhattan, NY'), 'New York City')


# ---------------------------------------------------------------------------
# Greenhouse dates
# ---------------------------------------------------------------------------
class GreenhouseDateTests(unittest.TestCase):
    def test_first_published_is_the_posting_date_not_updated_at(self):
        from scrapers.ats_scraper import GreenhouseScraper

        payload = {'jobs': [{
            'id': 7781659, 'title': 'Data Engineer I', 'location': {'name': 'Remote - US'},
            'absolute_url': 'https://job-boards.greenhouse.io/acme/jobs/7781659',
            'first_published': '2026-06-30T01:16:56-04:00',
            'updated_at': '2026-10-28T10:34:43-04:00',
            'requisition_id': '50323', 'application_deadline': '2026-11-15',
            'content': 'SQL ' * 100,
        }]}
        scraper = GreenhouseScraper()
        scraper._reset_diagnostics()
        scraper.safe_get = lambda url, **kw: FakeResponse(200, payload)
        job = scraper.fetch_board('acme')[0]
        self.assertEqual(job['date_posted'].date().isoformat(), '2026-06-30')
        self.assertEqual(job['source_updated_at'].date().isoformat(), '2026-10-28')
        self.assertEqual(job['requisition_id'], '50323')
        self.assertEqual(job['closing_date'].date().isoformat(), '2026-11-15')

    def test_no_first_published_means_no_date(self):
        from scrapers.ats_scraper import GreenhouseScraper

        payload = {'jobs': [{'id': 1, 'title': 'Data Analyst', 'updated_at': '2026-10-28T10:00:00Z',
                             'absolute_url': 'https://job-boards.greenhouse.io/acme/jobs/1'}]}
        scraper = GreenhouseScraper()
        scraper._reset_diagnostics()
        scraper.safe_get = lambda url, **kw: FakeResponse(200, payload)
        job = scraper.fetch_board('acme')[0]
        self.assertIsNone(job['date_posted'])
        self.assertEqual(job['date_posted_origin'], 'unknown')


# ---------------------------------------------------------------------------
# Workday career sites
# ---------------------------------------------------------------------------
BOARD = {'host': 'acme.wd1.myworkdayjobs.com', 'site': 'Careers', 'company': 'Acme Health'}


def _detail(title='Data Engineer', country='United States of America', start='2026-10-27',
            url='https://acme.wd1.myworkdayjobs.com/Careers/job/Columbus-OH/Data-Engineer_R100',
            **extra):
    info = {'title': title, 'jobDescription': '<p>SQL Server, SSIS, Python.</p>' * 20,
            'location': 'Columbus, OH', 'startDate': start, 'endDate': '2026-11-30',
            'jobReqId': 'R100', 'timeType': 'Full time', 'remoteType': 'Hybrid',
            'externalUrl': url, 'country': {'descriptor': country}}
    info.update(extra)
    return FakeResponse(200, {'jobPostingInfo': info})


class WorkdayScraperTests(unittest.TestCase):
    def setUp(self):
        self._saved = {k: getattr(Config, k) for k in (
            'WORKDAY_SEARCH_TERMS', 'WORKDAY_DETAIL_BUDGET_PER_BOARD',
            'WORKDAY_DETAIL_BUDGET', 'WORKDAY_REQUEST_PAUSE_SECONDS')}
        Config.WORKDAY_SEARCH_TERMS = ['data engineer']
        Config.WORKDAY_REQUEST_PAUSE_SECONDS = 0
        Config.WORKDAY_DETAIL_BUDGET_PER_BOARD = 10
        Config.WORKDAY_DETAIL_BUDGET = 100

    def tearDown(self):
        for key, value in self._saved.items():
            setattr(Config, key, value)

    def _scraper(self, postings, details, known=None):
        from scrapers.ats_scraper import WorkdayScraper

        scraper = WorkdayScraper(known_urls=known or {})
        routes = {'/jobs': FakeResponse(200, {'jobPostings': postings})}
        routes.update(details)
        scraper.session = FakeSession(routes)
        return scraper

    def test_a_posting_becomes_a_job_only_from_its_detail_record(self):
        scraper = self._scraper(
            [{'title': 'Data Engineer', 'externalPath': '/job/Columbus-OH/Data-Engineer_R100',
              'locationsText': 'Columbus, OH', 'postedOn': 'Posted Yesterday'}],
            {'/job/Columbus-OH/Data-Engineer_R100': _detail()})
        jobs = scraper.fetch_boards([BOARD])
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job['date_posted'].date().isoformat(), '2026-10-27')
        self.assertEqual(job['date_posted_origin'], 'workday_first_published')
        self.assertEqual(job['requisition_id'], 'R100')
        self.assertEqual(job['closing_date'].date().isoformat(), '2026-11-30')
        self.assertEqual(job['job_type'], 'full-time')
        self.assertEqual(job['source'], 'workday')
        self.assertEqual(job['company'], 'Acme Health')
        self.assertIn('(Hybrid)', job['location'])
        # The employer's own URL, never one assembled from parts.
        self.assertEqual(job['application_url'], _detail().json()['jobPostingInfo']['externalUrl'])

    def test_a_stored_posting_is_rediscovered_without_a_detail_read(self):
        stored = 'https://acme.wd1.myworkdayjobs.com/en-US/Careers/job/Columbus-OH/Data-Engineer_R100'
        scraper = self._scraper(
            [{'title': 'Data Engineer', 'externalPath': '/job/Columbus-OH/Data-Engineer_R100'}],
            {}, known={('acme.wd1.myworkdayjobs.com', '/careers/job/columbus-oh/data-engineer_r100'): stored})
        jobs = scraper.fetch_boards([BOARD])
        self.assertEqual([j['job_url'] for j in jobs], [stored])
        self.assertFalse([r for r in scraper.session.requested if r[0] == 'GET'])
        self.assertEqual(scraper.rediscovered, 1)

    def test_search_hits_are_screened_before_spending_a_detail_read(self):
        scraper = self._scraper(
            [{'title': 'Data Engineer', 'externalPath': '/job/Dublin/Data-Engineer_R1',
              'locationsText': 'Dublin, Ireland'},
             {'title': 'Senior Data Engineer', 'externalPath': '/job/Columbus/Senior_R2',
              'locationsText': 'Columbus, OH'},
             {'title': 'Registered Nurse', 'externalPath': '/job/Columbus/RN_R3',
              'locationsText': 'Columbus, OH'}],
            {})
        self.assertEqual(scraper.fetch_boards([BOARD]), [])
        self.assertFalse([r for r in scraper.session.requested if r[0] == 'GET'])

    def test_detail_records_that_cannot_be_trusted_are_dropped_or_undated(self):
        future = (datetime.now(timezone.utc) + timedelta(days=5)).date().isoformat()
        scraper = self._scraper(
            [{'title': 'Data Analyst', 'externalPath': '/job/A/Data-Analyst_R1'},
             {'title': 'Data Engineer', 'externalPath': '/job/B/Data-Engineer_R2'},
             {'title': 'Database Developer', 'externalPath': '/job/C/Database-Developer_R3'}],
            {'/job/A/': _detail('Data Analyst', country='Canada'),
             '/job/B/': _detail('Data Engineer', url=None),
             '/job/C/': _detail('Database Developer', start=future,
                                url='https://acme.wd1.myworkdayjobs.com/Careers/job/C/x_R3')})
        jobs = scraper.fetch_boards([BOARD])
        self.assertEqual([j['title'] for j in jobs], ['Database Developer'])
        self.assertIsNone(jobs[0]['date_posted'])
        self.assertEqual(scraper.skipped_non_us, 1)

    def test_detail_reads_are_budgeted(self):
        Config.WORKDAY_DETAIL_BUDGET_PER_BOARD = 1
        scraper = self._scraper(
            [{'title': 'Data Engineer', 'externalPath': f'/job/X/Data-Engineer_R{i}'} for i in range(3)],
            {'/job/X/': _detail()})
        scraper.fetch_boards([BOARD])
        self.assertEqual(scraper.details_read, 1)
        self.assertEqual(scraper.skipped_budget, 2)

    def test_an_unreachable_site_is_reported(self):
        from scrapers.ats_scraper import WorkdayScraper

        scraper = WorkdayScraper(known_urls={})
        scraper.session = FakeSession({'/jobs': FakeResponse(422)})
        self.assertEqual(scraper.fetch_boards([BOARD]), [])
        diag = scraper.board_diagnostics[0]
        self.assertFalse(diag['ok'])
        self.assertEqual(diag['slug'], 'acme/Careers')

    def test_configured_sites_are_well_formed(self):
        for board in Config.WORKDAY_BOARDS:
            with self.subTest(board=board.get('company')):
                self.assertRegex(board['host'], r'^[a-z0-9\-]+\.wd\d+\.myworkdayjobs\.com$')
                self.assertTrue(board['site'])
                self.assertTrue(board['company'])


# ---------------------------------------------------------------------------
# Oracle Recruiting Cloud enrichment, requisition and closing date
# ---------------------------------------------------------------------------
ORACLE_URL = ('https://iazuqy.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/en/'
              'sites/CX_1/job/10802')


class OracleEnrichmentTests(unittest.TestCase):
    def test_oracle_candidate_sites_are_identified(self):
        self.assertEqual(enrichment.identify(ORACLE_URL),
                         ('oracle', 'iazuqy.fa.ocs.oraclecloud.com|CX_1', '10802'))
        self.assertEqual(enrichment.identify(
            'https://eeho.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/jobsearch/job/348228'),
            ('oracle', 'eeho.fa.us2.oraclecloud.com|jobsearch', '348228'))

    def test_fetch_reads_text_flex_fields_dates_and_requisition(self):
        item = {'Title': 'Research Data Analyst I', 'ExternalDescriptionStr': '<p>Analyze research data.</p>',
                'ExternalQualificationsStr': '<p>SQL and Python.</p>',
                'ExternalPostedStartDate': '2026-10-27T19:30:05+00:00',
                'ExternalPostedEndDate': '2026-11-10T00:00:00+00:00',
                'RequisitionNumber': '10802', 'PrimaryLocation': 'San Francisco, CA',
                'requisitionFlexFields': [{'Prompt': 'Employee Class', 'Value': 'Limited Appt'},
                                          {'Prompt': 'FTE%', 'Value': '15'}]}
        session = FakeSession({'recruitingCEJobRequisitionDetails': FakeResponse(200, {'items': [item]})})
        payload = enrichment._fetch_oracle(session, 'iazuqy.fa.ocs.oraclecloud.com|CX_1', '10802')
        self.assertEqual(payload['posted_at'].date().isoformat(), '2026-10-27')
        self.assertEqual(payload['closing_date'].date().isoformat(), '2026-11-10')
        self.assertEqual(payload['requisition_id'], '10802')
        self.assertIn('Employee Class: Limited Appt.', payload['description'])
        self.assertIn('FTE%: 15.', payload['description'])
        self.assertFalse(payload['closed'])

    def test_missing_requisition_is_gone_only_when_the_site_still_lists_jobs(self):
        empty = FakeResponse(200, {'items': []})
        listed = FakeSession({'recruitingCEJobRequisitionDetails': empty,
                              'recruitingCEJobRequisitions': FakeResponse(
                                  200, {'items': [{'requisitionList': [{'Id': '1'}]}]})})
        unreadable = FakeSession({'recruitingCEJobRequisitionDetails': empty,
                                  'recruitingCEJobRequisitions': FakeResponse(403)})
        slug = 'iazuqy.fa.ocs.oraclecloud.com|CX_1'
        self.assertTrue(enrichment._fetch_oracle(listed, slug, '1')['closed'])
        self.assertFalse(enrichment._fetch_oracle(unreadable, slug, '1')['closed'])

    def test_enrich_records_requisition_and_closing_date(self):
        class Job:
            id, title, company, location = 1, 'Data Engineer', 'Acme', ''
            description, source = 'short', 'freehire'
            application_url = 'https://acme.wd1.myworkdayjobs.com/Careers/job/X/Data-Engineer_R100'
            job_url = date_posted = None
            date_posted_origin = 'unknown'
            application_url_status = verification_status = 'unverified'
            application_url_checked_at = last_verified_at = None
            description_partial, description_source, description_fetched_at = True, None, None
            requisition_id = closing_date = None

        job = Job()
        session = FakeSession({'/wday/cxs/': _detail()})
        result = enrichment.enrich_job(job, session)
        self.assertEqual(result['status'], enrichment.ENRICHED)
        self.assertEqual(job.requisition_id, 'R100')
        self.assertEqual(job.closing_date.date().isoformat(), '2026-11-30')


# ---------------------------------------------------------------------------
# Lifecycle and full-time checks
# ---------------------------------------------------------------------------
class ClosingDateLifecycleTests(unittest.TestCase):
    CLOSES = datetime(2026, 11, 4, tzinfo=timezone.utc)

    def _job(self, closing):
        return {'application_url_status': 'verified', 'date_posted': datetime(2026, 10, 28, tzinfo=timezone.utc),
                'last_verified_at': datetime(2026, 11, 4, 12, tzinfo=timezone.utc), 'closing_date': closing}

    def test_open_through_the_closing_day(self):
        now = datetime(2026, 11, 4, 20, tzinfo=timezone.utc)
        self.assertNotEqual(lifecycle.status_for(self._job(self.CLOSES), now=now), lifecycle.CLOSED)

    def test_closed_once_the_day_has_passed(self):
        now = datetime(2026, 11, 5, 1, tzinfo=timezone.utc)
        verdict = lifecycle.evaluate(self._job(self.CLOSES), now=now)
        self.assertEqual(verdict['status'], lifecycle.CLOSED)
        self.assertIn('2026-11-04', verdict['reason'])

    def test_no_deadline_is_not_a_deadline(self):
        now = datetime(2026, 11, 5, tzinfo=timezone.utc)
        self.assertNotEqual(lifecycle.status_for(self._job(None), now=now), lifecycle.CLOSED)


class PartialAppointmentTests(unittest.TestCase):
    def test_partial_fte_is_not_full_time(self):
        check = eligibility.assess_full_time('Research Data Analyst I',
                                             'Job Schedule: Day. FTE%: 15. Employee Class: Limited Appt.')
        self.assertEqual(check['status'], eligibility.FAIL)
        self.assertIn('15% FTE', check['reason'])

    def test_full_fte_is_not_a_failure(self):
        check = eligibility.assess_full_time('Research Data Analyst I', 'FTE%: 100. A great team.')
        self.assertNotEqual(check['status'], eligibility.FAIL)

    def test_a_full_time_feed_listing_survives_a_source_switch(self):
        # A Workday rediscovery moves `source` off github_newgrad; the earlier
        # full-time feed listing is still evidence.
        check = eligibility.assess_full_time('Data Engineer 1', 'Build pipelines.', 'workday',
                                             '["github_newgrad", "workday"]')
        self.assertEqual(check['status'], eligibility.OK)
        self.assertEqual(eligibility.assess_full_time('Data Engineer 1', 'Build pipelines.',
                                                      'workday', '["workday"]')['status'],
                         eligibility.UNKNOWN)

    def test_rescore_payload_carries_what_the_checks_read(self):
        from services.rescore import job_payload

        class Row:
            def __getattr__(self, name):
                return None
        payload = job_payload(Row())
        for key in ('source_list', 'closing_date', 'last_verified_at'):
            self.assertIn(key, payload)

    def test_limited_appointment_is_a_question(self):
        check = eligibility.assess_full_time(
            'Machine Learning Engineer', 'This is a grant funded, 18 month, Limited Appointment position.')
        self.assertEqual(check['status'], eligibility.REVIEW)


# ---------------------------------------------------------------------------
# Card summaries and the API filters that read the same rules
# ---------------------------------------------------------------------------
def _verdict(auth='unknown', opt='unknown', stem='unknown', timing='unknown'):
    return {'status': 'needs_review', 'checks': {
        'authorization': {'status': auth, 'reason': f'auth {auth}', 'evidence': None},
        'opt': {'status': opt, 'reason': f'opt {opt}', 'evidence': None},
        'stem_opt': {'status': stem, 'reason': f'stem {stem}', 'evidence': None},
        'timing': {'status': timing, 'reason': f'timing {timing}', 'evidence': None},
    }}


class SummaryStateTests(unittest.TestCase):
    def test_work_authorization_precedence(self):
        state = eligibility.work_authorization_state
        self.assertEqual(state(_verdict(auth='ok', stem='fail'))['state'], 'blocked')
        self.assertEqual(state(_verdict(auth='ok', opt='review'))['state'], 'verify')
        self.assertEqual(state(_verdict(auth='ok'))['state'], 'supported')
        self.assertEqual(state(_verdict())['state'], 'unknown')
        self.assertEqual(state(_verdict(auth='review'))['label'], 'Unclear — verify')
        self.assertIsNone(state(None)['state'])

    def test_start_fit(self):
        self.assertEqual(eligibility.start_fit_state(_verdict(timing='ok'))['state'], 'fits')
        self.assertEqual(eligibility.start_fit_state(_verdict(timing='fail'))['state'], 'conflict')
        self.assertEqual(eligibility.start_fit_state(_verdict())['state'], 'unknown')


class JobFilterApiTests(unittest.TestCase):
    """The SQL filters must agree with the Python definitions above."""

    @classmethod
    def setUpClass(cls):
        import json
        from backend.app import app
        from backend.models import Job, db

        cls.client = app.test_client()
        cls.ctx = app.app_context()
        cls.ctx.push()
        uri = str(app.config.get('SQLALCHEMY_DATABASE_URI', ''))
        assert 'instance/jobs.db' not in uri.replace('\\', '/'), uri
        db.create_all()
        Job.query.filter(Job.external_id.like('disc-rel-%')).delete(synchronize_session=False)
        now = datetime.now(timezone.utc)
        rows = {
            'blocked': (_verdict(auth='fail'), 'Columbus, OH', 'OH', 'onsite', 1),
            'verify': (_verdict(auth='review'), 'Austin, TX', 'TX', 'onsite', 30),
            'supported': (_verdict(auth='ok', timing='ok'), 'Remote - US', 'REMOTE', 'remote', 100),
            'unknown': (_verdict(timing='fail'), 'Atlanta, GA', 'GA', 'hybrid', 200),
        }
        cls.ids = {}
        for key, (verdict, loc, state, remote, hours_ago) in rows.items():
            job = Job(title=f'Data Engineer {key}', company=f'Filter Co {key}', location=loc,
                      description='SQL ' * 100, source='greenhouse', external_id=f'disc-rel-{key}',
                      job_url=f'https://example.test/disc-rel/{key}',
                      date_posted=now - timedelta(hours=hours_ago), date_scraped=now,
                      first_seen=(now - timedelta(hours=hours_ago)).replace(tzinfo=None),
                      last_seen=now, worksite_state=state, remote_type=remote,
                      lifecycle_status='NEEDS_VERIFICATION', is_hidden=False,
                      priority_breakdown=json.dumps({'eligibility': verdict}))
            db.session.add(job)
            db.session.flush()
            cls.ids[key] = job.id
        db.session.commit()

    @classmethod
    def tearDownClass(cls):
        from backend.models import Job, db
        Job.query.filter(Job.external_id.like('disc-rel-%')).delete(synchronize_session=False)
        db.session.commit()
        cls.ctx.pop()

    def _keys(self, **params):
        params.setdefault('per_page', 100)
        params.setdefault('search', 'Filter Co')
        response = self.client.get('/api/jobs', query_string=params)
        self.assertEqual(response.status_code, 200, response.get_data(as_text=True)[:300])
        found = {j['id'] for j in response.get_json()['jobs']}
        return {k for k, i in self.ids.items() if i in found}

    def test_work_auth_filter_matches_the_card_state(self):
        for state in ('blocked', 'verify', 'supported', 'unknown'):
            with self.subTest(state=state):
                self.assertEqual(self._keys(work_auth=state), {state})
        self.assertEqual(self._keys(work_auth='supported,verify,unknown'),
                         {'verify', 'supported', 'unknown'})

    def test_start_fit_filter(self):
        self.assertEqual(self._keys(start_fit='fits'), {'supported'})
        self.assertEqual(self._keys(start_fit='conflict'), {'unknown'})
        self.assertEqual(self._keys(start_fit='unknown'), {'blocked', 'verify'})

    def test_first_seen_filter_uses_first_seen(self):
        self.assertEqual(self._keys(first_seen_hours=48), {'blocked', 'verify'})

    def test_market_filter_reads_preferred_states_and_remote(self):
        self.assertEqual(self._keys(market='priority'), {'blocked', 'unknown'})
        self.assertEqual(self._keys(market='remote'), {'supported'})
        self.assertEqual(self._keys(market='priority_or_remote'),
                         {'blocked', 'unknown', 'supported'})

    def test_card_carries_the_states_and_posting_facts(self):
        response = self.client.get(f"/api/jobs/{self.ids['supported']}")
        data = response.get_json()
        data = data.get('job', data)
        self.assertEqual(data['eligibility']['work_authorization']['state'], 'supported')
        self.assertEqual(data['eligibility']['start_fit']['state'], 'fits')
        self.assertIn('requisition_id', data)
        self.assertIn('closing_date', data)


if __name__ == '__main__':
    unittest.main()
