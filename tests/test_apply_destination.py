"""Eligibility before ranking, and a working employer link on each card.

User brief, 2026-11-30. The regression cases are the user's, with the
employers' own wording:

* The Home Depot, Online Data Engineer -- "Minimum Years of Work Experience:
  2": a hard 2-year minimum, out of the main shortlist;
* Vestwell, Associate Software Engineer -- "0-2 years", relayed by Freehire:
  the employer's Greenhouse posting is found by requisition and gets the
  button, and a June 2027 start is "unconfirmed";
* KISS, Category Data Analyst -- "1-3 years ... (strong recent graduates with
  relevant internships considered)": the exception is shown, kept for review;
* Medtronic, Software Engineer II -- "OR Master's degree with a minimum of 0
  years" passes experience; "unrestricted U.S. work authorization at the time
  of hire and for the duration of employment" keeps it off the main list;
* Verkada, University Graduate 2027 -- a verified employer application and its
  explicit sponsorship wording;
* a generic careers redirect, a closed requisition and an aggregator-only
  listing never render a verified employer button.
"""

import json
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

os.environ.setdefault('JOBTRACKER_TEST', '1')
os.environ.setdefault('JOBTRACKER_DISABLE_STARTUP_TASKS', '1')

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app import app, db  # noqa: E402
from backend.models import Job  # noqa: E402
from services import apply_link, eligibility, shortlist  # noqa: E402
from services.experience import requirement_evidence  # noqa: E402
from services.ranking import apply_to_model, score_job  # noqa: E402
from services.sponsorship import assess_sponsorship  # noqa: E402

TAG = 'APPLY-DEST-TEST'
WORK = ('You will write SQL and T-SQL against SQL Server, build SSIS / ETL pipelines in '
        'Python, run data validation checks, model relational data and maintain Power BI '
        'dashboards. This is a full-time position. ') * 3

HOME_DEPOT = (
    'Minimum Qualifications: Must be 18 years of age or older. Must be legally permitted to '
    'work in the United States. Preferred Qualifications: Bachelors or Masters in a '
    'quantitative field (Analytics, Computer Science, Math, Physics, Statistics, etc.) or '
    'relevant work experience. Minimum Education: The knowledge, skills and abilities '
    "typically acquired through the completion of a bachelor's degree program or equivalent "
    'degree in a field of study related to the job. Minimum Years of Work Experience: 2 '
    'Preferred Years of Work Experience: 3 Minimum Leadership Experience: No previous '
    'leadership experience')
VESTWELL = (
    "As an Associate Software Engineer, you'll start your career on that team. Requirements "
    'The Necessities 0–2 years of professional experience. Experience building a full-stack '
    'application, for example an API backed by a database and a UI that uses it. Basic '
    'familiarity with SQL and relational databases.')
KISS = (
    'Qualifications 1–3 years of experience in data analysis, sales analysis, or business '
    'analytics — CPG, beauty, or retail experience preferred (strong recent graduates with '
    'relevant internships considered) Strong Excel skills (pivot tables, lookups, data '
    "cleaning). Bachelor’s degree in business, economics, statistics, or related field. "
    'Benefits Visa Sponsorships (100% paid by the company) i.e., New H-1B, H-1B Transfer, '
    'O-1, and Green Card')
MEDTRONIC = (
    "Required Qualifications Bachelor's degree and minimum of 2 years of relevant experience "
    "OR Master's degree with a minimum of 0 years relevant experience Preferred "
    'Qualifications Proficiency with Python and working knowledge of Java and CSS Familiarity '
    'with SQL and relational databases. U.S. Work Authorization & Sponsorship At Medtronic, '
    'U.S. work authorization sponsorship (H-1B, TN, J, etc.) is offered exclusively for '
    'Principal-level roles and above, where specialized expertise aligns with long-term '
    'business needs. Roles below the Principal level require candidates to possess '
    'unrestricted U.S. work authorization at the time of hire and for the duration of '
    'employment.')
VERKADA = (
    'What You Bring BS/MS in Computer Science or similar technical field of study Internship '
    'experience developing and launching products Working knowledge of Python and/or Go. '
    'Additional Information We do sponsor and take over sponsorship of employment visas for '
    'this role. If we make you an offer, we will make every reasonable effort to get you a '
    'visa.')


def _now():
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------------------
# 1. Experience, from the posting's own words
# ---------------------------------------------------------------------------

class ExperienceRequirementTests(unittest.TestCase):
    def check(self, title, text):
        return requirement_evidence(title, WORK + text)

    def test_home_depot_hard_two_year_minimum_is_excluded(self):
        result = self.check('Online Data Engineer', HOME_DEPOT)
        self.assertEqual(result['status'], 'excluded')
        self.assertEqual(result['required']['quote'], 'Minimum Years of Work Experience: 2')
        self.assertEqual(result['preferred']['quote'], 'Preferred Years of Work Experience: 3')

    def test_vestwell_zero_to_two_years_is_eligible(self):
        result = self.check('Associate, Software Engineer', VESTWELL)
        self.assertEqual(result['status'], 'eligible')
        self.assertIn('0–2 years of professional experience', result['required']['quote'])

    def test_kiss_one_to_three_with_a_recent_grad_exception_is_kept_for_review(self):
        result = self.check('Category Data Analyst', KISS)
        self.assertEqual(result['status'], 'exception')
        self.assertIn('recent graduates with relevant internships considered',
                      result['exception'])
        self.assertIn('1–3 years', result['required']['quote'])

    def test_medtronic_masters_plus_zero_passes(self):
        result = self.check('Software Engineer II - Advanced Manufacturing Engineering',
                            MEDTRONIC)
        self.assertEqual(result['status'], 'eligible')
        self.assertIn("Master's degree with a minimum of 0 years", result['alternative'])

    def test_verkada_shows_what_qualifies(self):
        result = self.check('Backend Software Engineer - University Graduate 2027', VERKADA)
        self.assertEqual(result['status'], 'eligible')
        self.assertEqual([q['kind'] for q in result['qualifies']], ['internships'])

    def test_a_junior_title_does_not_waive_a_hard_minimum(self):
        for title in ('Junior Data Engineer', 'Associate Data Engineer', 'Data Engineer I',
                      'Software Engineer - MTS'):
            with self.subTest(title=title):
                result = self.check(title, 'Requirements: minimum of 2 years of professional '
                                           'experience building data pipelines.')
                self.assertEqual(result['status'], 'excluded')

    def test_a_hard_one_year_minimum_is_review_experience(self):
        result = self.check('Data Analyst', 'Requirements: at least 1 year of professional '
                                            'experience in analytics.')
        self.assertEqual(result['status'], 'review')
        self.assertEqual(result['label'], 'Review experience')

    def test_internships_counting_toward_the_year_is_an_exception(self):
        result = self.check('Data Analyst', 'Requirements: 1+ years of experience, including '
                                            'internships, in analytics.')
        self.assertEqual(result['status'], 'exception')

    def test_contradictory_figures_are_unverified(self):
        result = self.check('Data Analyst', 'Requirements: 0-1 years of experience. Minimum '
                                            'of 4 years of experience required.')
        self.assertEqual(result['status'], 'unverified')

    def test_no_description_is_unverified(self):
        self.assertEqual(requirement_evidence('Data Engineer', '')['status'], 'unverified')

    def test_preferred_years_rank_but_never_screen(self):
        result = self.check('Data Analyst', 'Preferred Qualifications: 3+ years of experience '
                                            'with Tableau.')
        self.assertEqual(result['status'], 'eligible')
        self.assertEqual(result['preferred_years'], 3.0)

    def test_a_spelled_out_range_takes_its_floor(self):
        from services.experience import analyze_experience
        for text, years in (('Two to three years of relevant experience.', 2.0),
                            ('One to three years of relevant professional experience.', 1.0),
                            ('Eight to ten years of related experience.', 8.0)):
            with self.subTest(text=text):
                self.assertEqual(analyze_experience('Analyst', text)['required_years'], years)
        self.assertFalse(analyze_experience('Software Engineer 1', 'Basic Qualifications '
                                            'Two to three years of relevant experience.')['hard_drop'])

    def test_a_requirement_past_character_400_is_still_read(self):
        from services.experience import analyze_experience
        filler = 'Build and maintain reporting pipelines for the finance team ' * 12
        result = analyze_experience('Data Analyst', filler + 'Requires 5 years of experience.')
        self.assertEqual(result['required_years'], 5.0)
        self.assertLess(len(result['evidence'][0]), 300, 'evidence is the words around the figure')

    def test_professional_experience_without_a_number_asks_what_qualifies(self):
        result = self.check('Data Analyst', 'Requirements: professional experience with SQL '
                                            'is required.')
        self.assertEqual(result['status'], 'review')


class AuthorizationWordingTests(unittest.TestCase):
    def test_medtronic_unrestricted_for_the_duration_of_employment_is_quoted(self):
        # A soft refusal globally (a hard block would hide the row); the
        # shortlist shows it as a quoted conflict (ShortlistScreenTests).
        result = assess_sponsorship('Software Engineer II', MEDTRONIC)
        self.assertEqual(result['status'], 'yellow')
        self.assertIn('unrestricted U.S. work authorization', result['matched_text'])
        self.assertIn('for the duration of employment', result['evidence'])

    def test_bare_unrestricted_authorization_is_a_restriction_not_a_verdict(self):
        result = assess_sponsorship('Analyst', 'Requires unrestricted work authorization in '
                                               'the US.')
        self.assertEqual(result['status'], 'yellow')
        self.assertIn('how OPT is treated is not stated', result['reason'])

    def test_verkada_sponsorship_is_quoted(self):
        check = eligibility.assess_authorization(assess_sponsorship('Engineer', VERKADA))
        self.assertEqual(check['status'], eligibility.OK)
        self.assertIn('We do sponsor and take over sponsorship', check['evidence'])

    def test_kiss_benefits_list_visa_sponsorship(self):
        result = assess_sponsorship('Category Data Analyst', KISS)
        self.assertEqual(result['status'], 'green')
        self.assertIn('Visa Sponsorships', result['matched_text'])


# ---------------------------------------------------------------------------
# 2. The shortlist screens on those facts before it ranks
# ---------------------------------------------------------------------------

def _scored(title, text, company=f'{TAG} Co', **overrides):
    fields = dict(
        title=title, company=company, location='Columbus, OH', description=WORK + text,
        source='greenhouse', job_type='full-time',
        date_posted=_now() - timedelta(hours=6), first_seen=_now() - timedelta(hours=6),
        last_seen=_now(),
        application_url=f'https://boards.greenhouse.io/example/jobs/{abs(hash(title + text)) % 10**9}',
        application_url_status='verified', last_verified_at=_now(),
        application_url_checked_at=_now(), source_count=1, is_hidden=False,
        is_expired=False, is_applied=False, is_not_interested=False,
    )
    fields.update(overrides)
    job = Job(**fields)
    job.job_url = job.application_url
    apply_to_model(job, score_job(fields))
    return job


def _placed(data, job_id):
    for name, items in data['groups'].items():
        if any(i['id'] == job_id for i in items):
            return name
    for name in ('restricted_leads', 'already_applied', 'other_roles'):
        if any(i['id'] == job_id for i in data[name]):
            return name
    return None


def _item(data, job_id):
    for items in list(data['groups'].values()) + [data['restricted_leads'],
                                                  data['already_applied'], data['other_roles']]:
        for item in items:
            if item['id'] == job_id:
                return item
    return None


class ShortlistScreenTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()

    @classmethod
    def tearDownClass(cls):
        db.session.rollback()
        Job.query.filter(Job.company.like(f'{TAG}%')).delete(synchronize_session=False)
        db.session.commit()
        cls.ctx.pop()

    def add(self, job):
        db.session.add(job)
        db.session.commit()
        return job

    def test_home_depot_is_screened_out_and_counted(self):
        job = self.add(_scored('Online Data Engineer', HOME_DEPOT))
        data = shortlist.build_shortlist(Job, rows=[job])
        self.assertIsNone(_placed(data, job.id))
        self.assertEqual(data['counts']['excluded'].get('experience_minimum'), 1)

    def test_medtronic_passes_experience_but_is_not_on_the_main_list(self):
        job = self.add(_scored('Software Engineer II - Advanced Manufacturing Engineering',
                               MEDTRONIC))
        verdict = job.eligibility()
        self.assertEqual(verdict['checks']['experience']['status'], eligibility.OK)
        self.assertFalse(job.is_hidden)
        data = shortlist.build_shortlist(Job, rows=[job])
        self.assertEqual(_placed(data, job.id), 'conflict')
        item = _item(data, job.id)
        self.assertIn('unrestricted U.S. work authorization', item['category_reasons'][0])
        self.assertIn('for the duration of employment',
                      item['work_authorization']['future_sponsorship']['evidence'])
        self.assertEqual(item['placement'], 'conflict')
        self.assertNotEqual(item['action'], shortlist.APPLY_NOW)

    def test_kiss_keeps_the_exception_visible_and_is_reviewed(self):
        job = self.add(_scored('Category Data Analyst', KISS))
        item = shortlist.entry(job, job.eligibility(), 'B', [], [], _now(),
                               requirement=shortlist.requirement_for(job))
        self.assertEqual(item['experience']['status'], 'exception')
        self.assertIn('recent graduates', item['experience']['exception'])
        self.assertEqual(item['action'], shortlist.REVIEW_EXPERIENCE)

    def test_a_missing_start_reads_june_2027_start_unconfirmed(self):
        job = self.add(_scored('Associate, Software Engineer', VESTWELL))
        timing = shortlist.timing_evidence(shortlist.facts_for(job))
        self.assertTrue(timing['start_label'].startswith('June 2027 start unconfirmed'))
        self.assertEqual(timing['match_label'],
                         'Generic early-career listing — no graduation window stated')

    def test_apply_now_waits_on_a_verified_destination(self):
        job = self.add(_scored('Associate Data Engineer', VESTWELL))
        item = shortlist.entry(job, job.eligibility(), 'A', ['sql'], [], _now())
        self.assertFalse(item['apply']['verified'])
        self.assertNotEqual(item['action'], shortlist.APPLY_NOW)


# ---------------------------------------------------------------------------
# 3. The apply destination
# ---------------------------------------------------------------------------

class _Resp:
    def __init__(self, status=200, data=None, text='', url=None):
        self.status_code, self._data, self.text, self.url = status, data, text, url

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            import requests
            raise requests.HTTPError(f'{self.status_code} Client Error')


class _Http:
    """Routes by URL prefix; records every URL requested."""

    def __init__(self, routes):
        self.routes, self.requested = routes, []

    def _answer(self, url):
        self.requested.append(url)
        for prefix, response in self.routes.items():
            if url.startswith(prefix):
                return response(url) if callable(response) else response
        raise AssertionError(f'unexpected request: {url}')

    def get(self, url, **kwargs):
        return self._answer(url)

    def post(self, url, **kwargs):
        return self._answer(url)


GH_API = 'https://boards-api.greenhouse.io/v1/boards/'
VERKADA_URL = 'https://job-boards.greenhouse.io/verkada/jobs/5280545007'
VESTWELL_URL = 'https://job-boards.greenhouse.io/vestwell/jobs/8209363003'
RELAY = 'https://freehire.me/api/v1/go/associate-software-engineer-vestwell-mdpynsee'


def _snap(**fields):
    base = {'id': 1, 'title': 'Backend Software Engineer - University Graduate 2027',
            'company': 'Verkada', 'location': 'San Mateo, CA', 'requisition_id': '2298',
            'application_url': VERKADA_URL, 'job_url': VERKADA_URL, 'employer_apply_url': None,
            'source': 'greenhouse', 'source_upstream': None, 'source_upstream_id': None,
            'apply_link_status': None, 'employer_listings': []}
    base.update(fields)
    return base


def _gh_record(title, req, url):
    return _Resp(200, {'title': title, 'requisition_id': req, 'absolute_url': url,
                       'content': f'&lt;p&gt;{title} at the company.&lt;/p&gt;',
                       'location': {'name': 'San Mateo, CA'}})


class ApplyDestinationTests(unittest.TestCase):
    def test_verkada_greenhouse_form_is_verified(self):
        http = _Http({GH_API + 'verkada/jobs/5280545007': _gh_record(
            'Backend Software Engineer - University Graduate 2027', '2298', VERKADA_URL),
            VERKADA_URL: _Resp(200, text='<h1>Backend Software Engineer</h1>', url=VERKADA_URL)})
        result = apply_link.check(_snap(), session=http)
        self.assertEqual(result['status'], apply_link.VERIFIED, result['detail'])
        self.assertEqual(result['kind'], apply_link.FORM)
        self.assertEqual(result['url'], VERKADA_URL)
        self.assertTrue(all(c['ok'] for c in result['checks'].values()), result['checks'])

    def test_vestwell_relay_is_resolved_by_requisition_and_the_relay_is_never_fetched(self):
        http = _Http({GH_API + 'vestwell/jobs/8209363003': _gh_record(
            'Associate, Software Engineer', '671', VESTWELL_URL),
            VESTWELL_URL: _Resp(200, text='<h1>Associate, Software Engineer</h1>',
                                url=VESTWELL_URL)})
        snap = _snap(title='Associate, Software Engineer', company='Vestwell',
                     requisition_id='671', application_url=RELAY, job_url=RELAY,
                     source='freehire', source_upstream='greenhouse',
                     source_upstream_id='vestwell:8209363003')
        result = apply_link.check(snap, session=http)
        self.assertEqual(result['status'], apply_link.VERIFIED, result['detail'])
        self.assertEqual(result['url'], VESTWELL_URL)
        self.assertEqual(result['via'], 'requisition')
        self.assertEqual(result['source_listing'], RELAY)
        self.assertFalse(any('freehire' in u for u in http.requested))

    def test_a_generic_careers_redirect_is_not_verified(self):
        url = 'https://acme.wd1.myworkdayjobs.com/External/job/Boston-MA/Data-Analyst_R100'
        record = _Resp(200, {'jobPostingInfo': {'title': 'Data Analyst', 'jobReqId': 'R100',
                                                'externalUrl': url, 'canApply': True,
                                                'jobDescription': 'Acme data team.'}})
        http = _Http({'https://acme.wd1.myworkdayjobs.com/wday/cxs/': record,
                      url: _Resp(200, text='careers', url='https://acme.wd1.myworkdayjobs.com/External/jobs')})
        result = apply_link.check(_snap(title='Data Analyst', company='Acme', requisition_id='R100',
                                        application_url=url, job_url=url), session=http)
        self.assertEqual(result['status'], apply_link.GENERIC)

    def test_a_closed_requisition_is_closed_and_marks_the_link_dead(self):
        http = _Http({GH_API + 'verkada/jobs/5280545007': _Resp(404),
                      GH_API + 'verkada/jobs': _Resp(200, {'jobs': []})})
        result = apply_link.check(_snap(), session=http)
        self.assertEqual(result['status'], apply_link.CLOSED)
        job = Job(title='x', company='Verkada', application_url=VERKADA_URL,
                  application_url_status='verified')
        apply_link.apply_result(job, result)
        self.assertEqual(job.application_url_status, 'dead')
        self.assertFalse(apply_link.summary(job)['verified'])

    def test_workday_not_accepting_applications_is_closed(self):
        url = 'https://acme.wd1.myworkdayjobs.com/External/job/Boston-MA/Data-Analyst_R100'
        record = _Resp(200, {'jobPostingInfo': {'title': 'Data Analyst', 'jobReqId': 'R100',
                                                'canApply': False}})
        http = _Http({'https://acme.wd1.myworkdayjobs.com/wday/cxs/': record})
        result = apply_link.check(_snap(title='Data Analyst', company='Acme', requisition_id='R100',
                                        application_url=url, job_url=url), session=http)
        self.assertEqual(result['status'], apply_link.CLOSED)

    def test_a_different_requisition_is_a_mismatch(self):
        http = _Http({GH_API + 'verkada/jobs/5280545007': _gh_record(
            'Backend Software Engineer - University Graduate 2027', '9999', VERKADA_URL)})
        result = apply_link.check(_snap(), session=http)
        self.assertEqual(result['status'], apply_link.MISMATCH)

    def test_a_rename_at_the_stored_employer_url_verifies_and_says_so(self):
        # Dell's requisition 300003, read through its own Oracle URL, is now
        # titled "Senior Analyst, ...": the same posting, renamed.
        http = _Http({GH_API + 'verkada/jobs/5280545007': _gh_record(
            'Senior Backend Engineer', '2298', VERKADA_URL),
            VERKADA_URL: _Resp(200, text='<h1>Senior Backend Engineer</h1>', url=VERKADA_URL)})
        result = apply_link.check(_snap(), session=http)
        self.assertEqual(result['status'], apply_link.VERIFIED, result['detail'])
        self.assertEqual(result['renamed_to'], 'Senior Backend Engineer')
        self.assertIn('now titles it', result['checks']['requisition']['detail'])

    def test_a_different_title_found_from_a_relay_is_a_mismatch(self):
        http = _Http({GH_API + 'vestwell/jobs/8209363003': _gh_record(
            'Staff Platform Engineer', '671', VESTWELL_URL)})
        snap = _snap(title='Associate, Software Engineer', company='Vestwell',
                     requisition_id=None, application_url=RELAY, job_url=RELAY,
                     source_upstream='greenhouse', source_upstream_id='vestwell:8209363003')
        result = apply_link.check(snap, session=http)
        self.assertEqual(result['status'], apply_link.NOT_FOUND)
        self.assertFalse(result['checks']['requisition']['ok'])

    def test_an_aggregator_only_listing_is_unverified_and_keeps_the_source(self):
        url = 'https://www.linkedin.com/jobs/view/data-engineer-graduate-4448272958'
        http = _Http({})
        result = apply_link.check(_snap(title='Data Engineer Graduate', company='TikTok',
                                        application_url=url, job_url=url, source='linkedin'),
                                  session=http)
        self.assertEqual(result['status'], apply_link.NOT_FOUND)
        self.assertIn('Employer application link unverified', result['detail'])
        self.assertEqual(http.requested, [])
        job = Job(title='Data Engineer Graduate', company='TikTok', application_url=url,
                  job_url=url, application_url_status='verified')
        apply_link.apply_result(job, result)
        summary = apply_link.summary(job)
        self.assertFalse(summary['verified'])
        self.assertIsNone(summary['button_label'])
        self.assertEqual(summary['source_listing']['url'], url)

    def test_a_relay_that_records_a_visit_is_never_linked(self):
        job = Job(title='Data Engineer', company='Acme', application_url=RELAY, job_url=RELAY)
        summary = apply_link.summary(job)
        self.assertFalse(summary['verified'])
        self.assertIsNone(summary['url'])
        self.assertIsNone(summary['source_listing']['url'])
        self.assertTrue(summary['source_listing']['records_visit'])

    def test_a_page_with_no_record_needs_the_title_and_an_apply_path(self):
        url = 'https://careers.acme.example/jobs/data-analyst-123'
        thin = _Http({url: _Resp(200, text='<html>Join our team</html>', url=url)})
        snap = _snap(title='Data Analyst', company='Acme', requisition_id=None,
                     application_url=url, job_url=url)
        self.assertEqual(apply_link.check(snap, session=thin)['status'], apply_link.UNVERIFIED)
        full = _Http({url: _Resp(200, text='<h1>Data Analyst</h1> Acme <button>Apply now</button>',
                                 url=url)})
        result = apply_link.check(snap, session=full)
        self.assertEqual(result['status'], apply_link.VERIFIED, result['detail'])
        self.assertEqual(result['kind'], apply_link.POSTING)

    def test_a_workday_tenant_behind_a_waf_is_blocked_not_verified(self):
        # Freddie Mac and Marsh McLennan answer the CXS API with 403 and serve
        # a client-rendered shell page: an access limit, never a verification.
        url = 'https://freddiemac.wd5.myworkdayjobs.com/External/job/McLean-VA/Single-Family-Data-Analyst_JR17440'
        http = _Http({'https://freddiemac.wd5.myworkdayjobs.com/wday/cxs/': _Resp(403),
                      url: _Resp(200, text='<html><div id="root"></div>Single Family Data Analyst</html>',
                                 url=url)})
        result = apply_link.check(_snap(title='Single Family Data Analyst', company='Freddie Mac',
                                        requisition_id='JR17440', application_url=url, job_url=url),
                                  session=http)
        self.assertEqual(result['status'], apply_link.BLOCKED)
        self.assertIn('403', result['detail'])

    def test_a_timeout_keeps_the_last_known_status_and_queues_a_retry(self):
        job = Job(title='x', company='Verkada', application_url=VERKADA_URL,
                  employer_apply_url=VERKADA_URL, apply_link_status=apply_link.VERIFIED,
                  apply_link_kind=apply_link.FORM,
                  apply_link_verified_at=_now() - timedelta(hours=60))
        apply_link.apply_result(job, {'status': apply_link.UNREACHABLE,
                                      'detail': 'Read timed out'})
        self.assertEqual(job.apply_link_status, apply_link.VERIFIED)
        detail = json.loads(job.apply_link_detail)
        self.assertTrue(detail['retry_pending'])
        self.assertEqual(detail['attempts'], 1)
        self.assertTrue(apply_link.summary(job)['retry_pending'])
        self.assertFalse(apply_link.needs_check(job), 'a retry waits a couple of minutes')
        self.assertTrue(apply_link.needs_check(job, now=_now() + apply_link.RETRY_AFTER))

    def test_the_verified_button_is_labelled_by_kind(self):
        job = Job(title='x', company='Verkada', application_url=VERKADA_URL,
                  employer_apply_url=VERKADA_URL, apply_link_status=apply_link.VERIFIED,
                  apply_link_kind=apply_link.FORM)
        self.assertEqual(apply_link.summary(job)['button_label'], 'Apply on employer site')
        job.apply_link_kind = apply_link.POSTING
        self.assertEqual(apply_link.summary(job)['button_label'], 'Open employer posting')


class GreenhouseHostMigrationTests(unittest.TestCase):
    def test_the_old_board_host_bouncing_to_the_new_one_is_the_same_posting(self):
        from services import verification
        old = 'https://boards.greenhouse.io/relativity/jobs/8949325002?gh_jid=8949325002'
        new = 'https://job-boards.greenhouse.io/relativity/jobs/8949325002?gh_jid=8949325002'
        self.assertTrue(verification._same_posting(old, new))
        self.assertFalse(verification._same_posting(old, 'https://job-boards.greenhouse.io/relativity'))


class ApplyLinkEligibilityTests(unittest.TestCase):
    def test_a_relay_row_with_a_verified_employer_destination_passes_the_link_check(self):
        job = {'application_url': RELAY, 'employer_apply_url': VESTWELL_URL,
               'apply_link_status': 'verified', 'application_url_status': 'unverified',
               'date_posted': _now() - timedelta(days=2), 'last_verified_at': _now()}
        self.assertEqual(eligibility.assess_link(job)['status'], eligibility.OK)

    def test_a_relay_row_without_one_stays_review(self):
        job = {'application_url': RELAY, 'apply_link_status': 'not_found',
               'date_posted': _now() - timedelta(days=2)}
        self.assertEqual(eligibility.assess_link(job)['status'], eligibility.REVIEW)


if __name__ == '__main__':
    unittest.main()
