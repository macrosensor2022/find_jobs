"""Description enrichment from the employer's own ATS (Phase 6).

689 of 882 stored postings had no usable description, which pinned their
match score into a 53-58 band and held them at REVIEW. The text was not
missing from the world, only from our copy: those jobs carried a real
Greenhouse / Lever / Ashby / SmartRecruiters / Workday apply URL. Workday
alone accounts for 265 of them -- the insurers, utilities, health systems and
manufacturers whose early-career roles never reach a startup ATS.

The first live run enriched 115, found 20 postings that had been removed, and
corrected 49 posting dates — **48 of which moved older**. One "Junior Data
Engineer" that the GitHub feed dated 2026-08-18 was actually first published
2020-02-07. The dashboard had been presenting years-old reqs as fresh.

These tests pin the rules that make that safe:

* a create-time field may become ``date_posted``; ``updated_at`` never can
* a 404 from a *live* board means the posting is gone; a dead board means
  nothing about the posting
* missing text is left missing — never manufactured
* a good stored description is never traded for a thinner fetched one
* discovery provenance (``source``) and description provenance
  (``description_source``) stay separate
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import Config  # noqa: E402
from services.enrichment import (  # noqa: E402
    BLOCKED, EMPTY, ENRICHED, FAILED, GONE, MIN_IMPROVEMENT_CHARS, OUTCOMES,
    SUPPORTED_PLATFORMS, UNCHANGED, UNSUPPORTED, candidate_url, enrich_job,
    identify, needs_enrichment,
)


def _now():
    return datetime.now(timezone.utc)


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
    """Maps URL substrings to responses, and records what was requested."""

    def __init__(self, routes):
        self.routes = routes
        self.requested = []

    def post(self, url, **kwargs):
        return self.get(url, **kwargs)

    def get(self, url, **kwargs):
        self.requested.append(url)
        for fragment, response in self.routes.items():
            if fragment in url:
                if isinstance(response, Exception):
                    raise response
                return response
        return FakeResponse(404)


class FakeJob:
    """The subset of Job that enrichment reads and writes."""

    def __init__(self, **kwargs):
        self.id = kwargs.get('id', 1)
        self.title = kwargs.get('title', 'Data Engineer')
        self.company = kwargs.get('company', 'Acme')
        self.location = kwargs.get('location', '')
        self.description = kwargs.get('description', 'Category: AI/ML/Data')
        self.source = kwargs.get('source', 'github_newgrad')
        self.application_url = kwargs.get(
            'application_url', 'https://boards.greenhouse.io/acme/jobs/123')
        self.job_url = kwargs.get('job_url', None)
        self.date_posted = kwargs.get('date_posted')
        self.date_posted_origin = kwargs.get('date_posted_origin', 'feed')
        self.application_url_status = kwargs.get('application_url_status',
                                                 'unverified')
        self.application_url_checked_at = None
        self.last_verified_at = None
        self.verification_status = kwargs.get('verification_status',
                                              'unverified')
        self.description_partial = True
        self.description_source = None
        self.description_fetched_at = None


LONG = 'We build ETL pipelines in SQL Server and Python. ' * 20


# ---------------------------------------------------------------------------
# URL identification
# ---------------------------------------------------------------------------
class IdentifyTests(unittest.TestCase):
    SUPPORTED = [
        ('https://job-boards.greenhouse.io/celonis/jobs/7781716003?gh_jid=7781716003',
         ('greenhouse', 'celonis', '7781716003')),
        ('https://boards.greenhouse.io/toast/jobs/8038744',
         ('greenhouse', 'toast', '8038744')),
        ('https://jobs.lever.co/meds/366be0ea-89b9-4193-a486-a92f3ee4d1d6/apply',
         ('lever', 'meds', '366be0ea-89b9-4193-a486-a92f3ee4d1d6')),
        ('https://jobs.ashbyhq.com/quora/452afc2e-0c79-41f8-8201-1aab7df775db/application',
         ('ashby', 'quora', '452afc2e-0c79-41f8-8201-1aab7df775db')),
        ('https://jobs.smartrecruiters.com/Tesla/744000012345',
         ('smartrecruiters', 'Tesla', '744000012345')),
    ]

    def test_supported_urls_resolve_to_platform_slug_and_id(self):
        for url, expected in self.SUPPORTED:
            with self.subTest(url=url[:48]):
                self.assertEqual(identify(url), expected)

    def test_unsupported_hosts_are_declined_not_guessed(self):
        """iCIMS, Oracle, Workable and LinkedIn expose no public per-job JSON
        we can rely on, so they are left alone rather than scraped
        speculatively. Workday *is* supported -- see WorkdayTests."""
        for url in ('https://www.linkedin.com/jobs/view/123',
                    'https://careers.jhuapl.edu/jobs/57801?icims=1',
                    'https://apply.workable.com/gen/j/CBFA85E3A4/apply',
                    'https://egug.fa.us2.oraclecloud.com/hcmUI/x',
                    'https://careers.capgemini.com/job/New-York-NY-Junior'):
            with self.subTest(url=url[:44]):
                self.assertIsNone(identify(url))

    def test_malformed_input_is_safe(self):
        for value in (None, '', 'not a url', 'http://', 'ftp://x/y'):
            with self.subTest(value=value):
                self.assertIsNone(identify(value))

    def test_every_supported_platform_has_a_fetcher(self):
        for _url, (platform, _slug, _id) in self.SUPPORTED:
            self.assertIn(platform, SUPPORTED_PLATFORMS)


# ---------------------------------------------------------------------------
# Candidate selection
# ---------------------------------------------------------------------------
class CandidateTests(unittest.TestCase):
    def test_thin_descriptions_need_enrichment(self):
        self.assertTrue(needs_enrichment(FakeJob(description='Category: AI')))
        self.assertTrue(needs_enrichment(FakeJob(description='')))
        self.assertTrue(needs_enrichment(FakeJob(description=None)))

    def test_full_descriptions_do_not(self):
        self.assertFalse(needs_enrichment(FakeJob(description=LONG)))

    def test_apply_url_is_preferred_over_listing_url(self):
        job = FakeJob(application_url='https://a/apply', job_url='https://b/x')
        self.assertEqual(candidate_url(job), 'https://a/apply')

    def test_listing_url_is_the_fallback(self):
        job = FakeJob(application_url=None, job_url='https://b/x')
        self.assertEqual(candidate_url(job), 'https://b/x')


# ---------------------------------------------------------------------------
# Greenhouse
# ---------------------------------------------------------------------------
class GreenhouseTests(unittest.TestCase):
    def _session(self, payload, status=200):
        return FakeSession({'/jobs/123': FakeResponse(status, payload)})

    def test_description_is_fetched_and_stored(self):
        job = FakeJob()
        session = self._session({'content': f'<p>{LONG}</p>',
                                 'first_published': '2026-07-08T09:51:58-04:00'})
        result = enrich_job(job, session)
        self.assertEqual(result['status'], ENRICHED)
        self.assertGreater(len(job.description), Config.MIN_DESCRIPTION_CHARS)
        self.assertNotIn('<p>', job.description)

    def test_first_published_becomes_the_posting_date(self):
        job = FakeJob(date_posted=_now() - timedelta(days=3))
        session = self._session({'content': LONG,
                                 'first_published': '2020-02-07T15:32:54+00:00',
                                 'updated_at': '2026-09-09T18:27:44+00:00'})
        result = enrich_job(job, session)
        self.assertTrue(result['date_corrected'])
        self.assertEqual(job.date_posted.year, 2020)
        self.assertEqual(job.date_posted_origin, 'greenhouse_first_published')

    def test_updated_at_never_becomes_the_posting_date(self):
        """The rule that keeps a re-published req from looking brand new."""
        original = _now() - timedelta(days=40)
        job = FakeJob(date_posted=original)
        session = self._session({'content': LONG,
                                 'updated_at': _now().isoformat()})
        enrich_job(job, session)
        self.assertEqual(job.date_posted, original)
        self.assertEqual(job.date_posted_origin, 'feed')

    def test_a_future_posting_date_is_rejected(self):
        job = FakeJob(date_posted=None)
        session = self._session({
            'content': LONG,
            'first_published': (_now() + timedelta(days=5)).isoformat()})
        enrich_job(job, session)
        self.assertIsNone(job.date_posted)

    def test_a_live_board_that_404s_the_job_means_it_is_gone(self):
        job = FakeJob()
        session = FakeSession({
            '/jobs/123': FakeResponse(404),
            '/boards/acme/jobs': FakeResponse(200, {'jobs': []}),   # board alive
        })
        result = enrich_job(job, session)
        self.assertEqual(result['status'], GONE)
        self.assertEqual(job.application_url_status, 'dead')
        self.assertIsNotNone(job.last_verified_at)

    def test_a_dead_board_says_nothing_about_the_job(self):
        job = FakeJob()
        session = FakeSession({
            '/jobs/123': FakeResponse(404),
            '/boards/acme/jobs': FakeResponse(404),   # board itself gone
        })
        result = enrich_job(job, session)
        self.assertNotEqual(result['status'], GONE)
        self.assertNotEqual(job.application_url_status, 'dead')

    def test_enrichment_verifies_the_apply_url(self):
        job = FakeJob()
        enrich_job(job, self._session({'content': LONG}))
        self.assertEqual(job.application_url_status, 'verified')
        self.assertIsNotNone(job.application_url_checked_at)
        self.assertIsNotNone(job.last_verified_at)

    def test_empty_content_is_not_manufactured(self):
        job = FakeJob(description='Category: AI')
        result = enrich_job(job, self._session({'content': ''}))
        self.assertEqual(result['status'], EMPTY)
        self.assertEqual(job.description, 'Category: AI')
        self.assertIsNone(job.description_source)


# ---------------------------------------------------------------------------
# Lever / Ashby / SmartRecruiters
# ---------------------------------------------------------------------------
class OtherPlatformTests(unittest.TestCase):
    def test_lever_epoch_created_at_becomes_the_posting_date(self):
        job = FakeJob(application_url='https://jobs.lever.co/meds/'
                                      '366be0ea-89b9-4193-a486-a92f3ee4d1d6')
        epoch_ms = int((_now() - timedelta(days=12)).timestamp() * 1000)
        session = FakeSession({'/postings/meds/': FakeResponse(
            200, {'descriptionPlain': LONG, 'createdAt': epoch_ms,
                  'categories': {'location': 'Boston, MA'}})})
        result = enrich_job(job, session)
        self.assertEqual(result['status'], ENRICHED)
        self.assertEqual(job.date_posted_origin, 'lever_first_published')
        self.assertAlmostEqual(
            (_now() - job.date_posted).days, 12, delta=1)

    def test_ashby_matches_the_job_inside_the_board_payload(self):
        job_id = '452afc2e-0c79-41f8-8201-1aab7df775db'
        job = FakeJob(application_url=f'https://jobs.ashbyhq.com/quora/{job_id}')
        session = FakeSession({'/job-board/quora': FakeResponse(200, {'jobs': [
            {'id': 'other-id', 'descriptionPlain': 'nope'},
            {'id': job_id, 'descriptionPlain': LONG,
             'publishedAt': '2026-05-18T21:03:00+00:00'},
        ]})})
        result = enrich_job(job, session)
        self.assertEqual(result['status'], ENRICHED)
        self.assertIn('ETL pipelines', job.description)

    def test_ashby_job_absent_from_a_live_board_is_gone(self):
        job = FakeJob(application_url='https://jobs.ashbyhq.com/quora/'
                                      '452afc2e-0c79-41f8-8201-1aab7df775db')
        session = FakeSession({'/job-board/quora': FakeResponse(
            200, {'jobs': [{'id': 'someone-else'}]})})
        self.assertEqual(enrich_job(job, session)['status'], GONE)

    def test_smartrecruiters_sections_are_concatenated(self):
        job = FakeJob(application_url='https://jobs.smartrecruiters.com/Tesla/7440001')
        session = FakeSession({'/postings/7440001': FakeResponse(200, {
            'jobAd': {'sections': {
                'companyDescription': {'text': '<p>About us. </p>'},
                'jobDescription': {'text': f'<p>{LONG}</p>'},
                'qualifications': {'text': '<p>SQL required.</p>'}}},
            'releasedDate': '2026-08-01T00:00:00Z',
            'location': {'city': 'Austin'}})})
        result = enrich_job(job, session)
        self.assertEqual(result['status'], ENRICHED)
        self.assertIn('About us', job.description)
        self.assertIn('SQL required', job.description)


class WorkdayTests(unittest.TestCase):
    """265 stored postings point at Workday -- the traditional employers."""

    URL = ('https://aoins.wd5.myworkdayjobs.com/AutoOwners/job/Lansing-MI/'
           'Business-Intelligence-Developer_R_13426-1')

    def test_tenant_site_and_path_are_parsed(self):
        self.assertEqual(
            identify(self.URL),
            ('workday', 'aoins|wd5|AutoOwners',
             '/job/Lansing-MI/Business-Intelligence-Developer_R_13426-1'))

    def test_an_optional_locale_segment_is_handled(self):
        platform, slug, path = identify(
            'https://crowe.wd12.myworkdayjobs.com/en-US/external_careers'
            '/job/Chicago-IL-USA/AI-Engineering-Intern_R-5')
        self.assertEqual(platform, 'workday')
        self.assertEqual(slug, 'crowe|wd12|external_careers')
        self.assertTrue(path.startswith('/job/'))

    def test_start_date_becomes_the_posting_date(self):
        job = FakeJob(application_url=self.URL, date_posted=None)
        session = FakeSession({'/wday/cxs/': FakeResponse(200, {
            'jobPostingInfo': {
                'jobDescription': f'<p>{LONG}</p>',
                'startDate': '2026-03-25',
                'postedOn': 'Posted 30+ Days Ago',
                'title': 'Business Intelligence Developer',
                'location': 'Lansing, MI'}})})
        result = enrich_job(job, session)
        self.assertEqual(result['status'], ENRICHED)
        self.assertEqual(job.date_posted.date().isoformat(), '2026-03-25')
        self.assertEqual(job.date_posted_origin, 'workday_first_published')

    def test_the_relative_posted_on_string_is_never_used_as_a_date(self):
        """"Posted 30+ Days Ago" cannot become a date without inventing
        precision, so a posting without startDate keeps whatever it had."""
        job = FakeJob(application_url=self.URL, date_posted=None)
        session = FakeSession({'/wday/cxs/': FakeResponse(200, {
            'jobPostingInfo': {'jobDescription': LONG,
                               'postedOn': 'Posted 30+ Days Ago'}})})
        result = enrich_job(job, session)
        self.assertEqual(result['status'], ENRICHED)
        self.assertIsNone(job.date_posted)
        self.assertFalse(result['date_corrected'])

    def test_a_live_site_that_404s_the_job_means_it_is_gone(self):
        job = FakeJob(application_url=self.URL)
        session = FakeSession({
            '/wday/cxs/aoins/AutoOwners/job/': FakeResponse(404),
            '/wday/cxs/aoins/AutoOwners/jobs': FakeResponse(200, {'total': 219}),
        })
        self.assertEqual(enrich_job(job, session)['status'], GONE)
        self.assertEqual(job.application_url_status, 'dead')

    def test_a_dead_site_says_nothing_about_the_job(self):
        job = FakeJob(application_url=self.URL)
        session = FakeSession({
            '/wday/cxs/aoins/AutoOwners/job/': FakeResponse(404),
            '/wday/cxs/aoins/AutoOwners/jobs': FakeResponse(404),
        })
        self.assertNotEqual(enrich_job(job, session)['status'], GONE)
        self.assertNotEqual(job.application_url_status, 'dead')

    def test_non_workday_hosts_are_not_claimed(self):
        for url in ('https://careers.jhuapl.edu/jobs/57801',
                    'https://non-clinical-emory.icims.com/jobs/150075/job',
                    'https://egug.fa.us2.oraclecloud.com/hcmUI/x'):
            with self.subTest(url=url[:40]):
                self.assertIsNone(identify(url))


# ---------------------------------------------------------------------------
# Safety rules
# ---------------------------------------------------------------------------
class SafetyTests(unittest.TestCase):
    def _gh(self, payload):
        return FakeSession({'/jobs/123': FakeResponse(200, payload)})

    def test_a_good_description_is_not_replaced_by_a_thinner_one(self):
        rich = LONG * 3
        job = FakeJob(description=rich)
        result = enrich_job(job, self._gh({'content': 'short text'}))
        self.assertEqual(result['status'], UNCHANGED)
        self.assertEqual(job.description, rich)

    def test_a_materially_richer_description_does_replace(self):
        job = FakeJob(description=LONG)
        bigger = LONG + ('x' * (MIN_IMPROVEMENT_CHARS + 50))
        result = enrich_job(job, self._gh({'content': bigger}))
        self.assertEqual(result['status'], ENRICHED)

    def test_unchanged_still_counts_as_a_url_verification(self):
        job = FakeJob(description=LONG * 3)
        enrich_job(job, self._gh({'content': 'short'}))
        self.assertEqual(job.application_url_status, 'verified')

    def test_discovery_provenance_is_preserved(self):
        """`source` says who found it; `description_source` says who supplied
        the text. Enrichment must not rewrite the former."""
        job = FakeJob(source='github_newgrad')
        enrich_job(job, self._gh({'content': LONG}))
        self.assertEqual(job.source, 'github_newgrad')
        self.assertEqual(job.description_source, 'greenhouse')
        self.assertIsNotNone(job.description_fetched_at)

    def test_an_existing_location_is_never_overwritten(self):
        job = FakeJob(location='Portland, ME')
        session = FakeSession({'/jobs/123': FakeResponse(200, {
            'content': LONG, 'location': {'name': 'Remote'}})})
        enrich_job(job, session)
        self.assertEqual(job.location, 'Portland, ME')

    def test_an_empty_location_is_filled(self):
        job = FakeJob(location='')
        session = FakeSession({'/jobs/123': FakeResponse(200, {
            'content': LONG, 'location': {'name': 'Austin, TX'}})})
        enrich_job(job, session)
        self.assertEqual(job.location, 'Austin, TX')

    def test_network_failure_is_recorded_not_raised(self):
        """One unreachable board must not stop a run over hundreds of jobs."""
        job = FakeJob()
        session = FakeSession({'/jobs/123': OSError('connection reset')})
        result = enrich_job(job, session)
        self.assertEqual(result['status'], FAILED)
        self.assertIn('connection reset', result['reason'])
        self.assertEqual(job.description, 'Category: AI/ML/Data')

    def test_failure_does_not_mark_the_url_dead(self):
        """A network error is not evidence the posting is gone."""
        job = FakeJob()
        enrich_job(job, FakeSession({'/jobs/123': OSError('timeout')}))
        self.assertNotEqual(job.application_url_status, 'dead')

    def test_unsupported_url_is_skipped_cleanly(self):
        job = FakeJob(application_url='https://pnc.wd5.myworkdayjobs.com/x')
        result = enrich_job(job, FakeSession({}))
        self.assertEqual(result['status'], UNSUPPORTED)
        self.assertEqual(job.description, 'Category: AI/ML/Data')

    def test_dry_run_changes_nothing(self):
        job = FakeJob()
        before = (job.description, job.date_posted, job.application_url_status)
        result = enrich_job(job, self._gh({'content': LONG}), apply_changes=False)
        self.assertEqual(result['status'], ENRICHED)
        self.assertEqual(
            (job.description, job.date_posted, job.application_url_status),
            before)

    def test_every_outcome_is_a_declared_constant(self):
        cases = [
            (FakeJob(), self._gh({'content': LONG})),
            (FakeJob(description=LONG * 3), self._gh({'content': 'x'})),
            (FakeJob(), self._gh({'content': ''})),
            (FakeJob(application_url='https://x.example/y'), FakeSession({})),
            (FakeJob(), FakeSession({'/jobs/123': OSError('x')})),
        ]
        for job, session in cases:
            self.assertIn(enrich_job(job, session)['status'], OUTCOMES)

    def test_a_403_is_blocked_not_failed(self):
        """Several Workday tenants sit behind a WAF. Being refused is an
        access limitation on our side, never evidence about the posting."""
        job = FakeJob(application_url='https://citi.wd5.myworkdayjobs.com/2/job/X')
        session = FakeSession({'/wday/cxs/': FakeResponse(403)})
        result = enrich_job(job, session)
        self.assertEqual(result['status'], BLOCKED)
        self.assertNotEqual(job.application_url_status, 'dead')
        self.assertEqual(job.description, 'Category: AI/ML/Data')

    def test_blocked_is_distinct_from_gone(self):
        """403 and "removed from a live board" must never be conflated."""
        self.assertNotEqual(BLOCKED, GONE)
        self.assertIn(BLOCKED, OUTCOMES)

    def test_enrichment_never_deletes_a_record(self):
        import inspect

        import services.enrichment as module
        source = inspect.getsource(module)
        for banned in ('session.delete', 'query.delete', 'DELETE FROM',
                       'DROP TABLE', 'TRUNCATE'):
            self.assertNotIn(banned, source)


if __name__ == '__main__':
    unittest.main()
