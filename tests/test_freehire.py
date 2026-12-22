"""Freehire adapter: parsing, dates, filtering, dedupe, failure isolation.

Fixtures are trimmed copies of what ``GET /api/v1/jobs/search`` returned on
2026-10-09 (same field names, same shapes, same ``utm_source`` tag on the
employer URL). Nothing here reaches the network — the suite blocks sockets —
and the database tests run against the isolated test database, tagged so they
only ever touch their own rows.

The invariants these protect:

* Freehire's ``created_at`` is when *Freehire* first recorded a listing. It is
  discovery metadata and never becomes ``date_posted``.
* A restated ``posted_at`` (later than Freehire's first sighting, or flagged
  ``fake_freshness``) is dropped, not adjusted.
* Apply stays disabled until the employer link itself is verified.
"""

import os
import sys
import unittest
from unittest import mock
from datetime import datetime, timedelta, timezone

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import Config  # noqa: E402
from scrapers.freehire_scraper import (  # noqa: E402
    EXCLUDED_EMPLOYMENT_TYPES, FreehireScraper, is_aggregator_upstream,
    strip_tracking, trusted_posting_date,
)
from services import enrichment  # noqa: E402
from services.dedupe import normalize_url, prefer, source_rank  # noqa: E402

TAG = 'FreehireTestCo'


def _iso(dt):
    return dt.strftime('%Y-%m-%dT%H:%M:%SZ')


def _ago(**kwargs):
    return datetime.now(timezone.utc) - timedelta(**kwargs)


DESCRIPTION_PREVIEW = (
    '<p><strong>Department:</strong> Data</p>\n<p>As an <strong>entry-level '
    'Data Engineer</strong> you will build pipelines in Python and SQL on '
    'BigQuery. New graduates welcome; 0-2 years of experience. Bachelor\'s '
    'degree in Computer Science or a related field.</p>' + '<p>More.</p>' * 60
)


def _item(**overrides):
    """One job object in the search endpoint's wire shape."""
    created = overrides.pop('created', _ago(hours=6))
    posted = overrides.pop('posted', _ago(hours=8))
    item = {
        'public_slug': 'data-engineer-acme-3idxkwwu',
        'source': 'greenhouse',
        'manually_added': False,
        'external_id': 'acme:8262437',
        'url': ('https://boards.greenhouse.io/acme/jobs/8262437'
                '?gh_jid=8262437&utm_source=freehire.me'),
        'title': 'Data Engineer',
        'company': TAG,
        'company_slug': 'freehiretestco',
        'location': 'Somerville, MA',
        'description': DESCRIPTION_PREVIEW,
        'countries': ['us'],
        'regions': ['north_america'],
        'cities': ['Somerville'],
        'posted_at': _iso(posted) if posted else None,
        'created_at': _iso(created) if created else None,
        'updated_at': _iso(_ago(minutes=5)),
        'last_seen_at': _iso(_ago(minutes=5)),
        'closed_at': None,
        'auto_apply_available': True,
        'enrichment': {
            'employment_type': 'full_time',
            'category': 'data_engineering',
            # Freehire's own LLM labels. Present here precisely so the tests
            # can show they are ignored.
            'seniority': 'senior',
            'visa_sponsorship': True,
            'experience_years_min': 0,
            'salary_min': 80000, 'salary_max': 125000,
            'salary_currency': 'USD', 'salary_period': 'year',
        },
        'reality': {'class': 'fresh', 'age_days': 0, 'repost_count': 1,
                    'mass_posting_count': 1, 'fake_freshness': False},
    }
    item.update(overrides)
    return item


class FakeResponse:
    def __init__(self, status_code, payload=None, headers=None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f'{self.status_code} Client Error',
                                     response=self)


class FakeSession:
    """Serves a queue of responses (or exceptions) and records each call."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.headers = {}
        self.verify = True

    def get(self, url, params=None, timeout=None, **kwargs):
        self.calls.append({'url': url, 'params': params, 'timeout': timeout})
        response = self.responses.pop(0) if self.responses else FakeResponse(
            200, {'data': [], 'meta': {'total': 0}})
        if isinstance(response, Exception):
            raise response
        return response


def _scraper(responses=(), **config):
    sleeps = []
    originals = {}
    for key, value in config.items():
        originals[key] = getattr(Config, key)
        setattr(Config, key, value)
    try:
        scraper = FreehireScraper(session=FakeSession(responses),
                                  sleep=sleeps.append)
    finally:
        for key, value in originals.items():
            setattr(Config, key, value)
    scraper.sleeps = sleeps
    return scraper


def _page(*items):
    return FakeResponse(200, {'data': list(items),
                              'meta': {'total': len(items), 'limit': 50,
                                       'offset': 0}})


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
class ParsingTests(unittest.TestCase):
    def setUp(self):
        self.scraper = _scraper()

    def test_maps_fields_and_keeps_source_attribution(self):
        job = self.scraper.parse_job_listing(_item())
        self.assertEqual(job['source'], 'freehire')
        # Freehire's own record id is the external id.
        self.assertEqual(job['external_id'], 'data-engineer-acme-3idxkwwu')
        self.assertEqual(job['source_upstream'], 'greenhouse')
        self.assertEqual(job['source_upstream_id'], 'acme:8262437')
        self.assertEqual(job['company'], TAG)
        self.assertEqual(job['location'], 'Somerville, MA')
        self.assertEqual(job['job_type'], 'full-time')

    def test_employer_url_is_kept_without_freehire_tracking(self):
        job = self.scraper.parse_job_listing(_item())
        expected = 'https://boards.greenhouse.io/acme/jobs/8262437?gh_jid=8262437'
        self.assertEqual(job['application_url'], expected)
        self.assertEqual(job['job_url'], expected)
        self.assertNotIn('freehire', job['application_url'])

    def test_apply_link_starts_unchecked(self):
        job = self.scraper.parse_job_listing(_item())
        self.assertNotEqual(job['application_url_status'], 'verified')

    def test_description_is_cleaned_and_marked_partial(self):
        job = self.scraper.parse_job_listing(_item())
        self.assertNotIn('<p>', job['description'])
        self.assertIn('entry-level Data Engineer', job['description'])
        self.assertTrue(job['description_partial'])

    def test_freehire_llm_labels_are_not_imported_as_evidence(self):
        job = self.scraper.parse_job_listing(_item())
        for key in ('seniority_level', 'sponsorship_status', 'visa_sponsorship',
                    'experience_years_min'):
            self.assertNotIn(key, job)
        self.assertIsNone(job['salary_min'])
        self.assertIsNone(job['salary_max'])

    def test_missing_identity_title_or_url_is_rejected(self):
        for field in ('public_slug', 'title', 'url'):
            with self.subTest(field=field):
                self.assertIsNone(self.scraper.parse_job_listing(_item(**{field: None})))
        self.assertEqual(self.scraper.skipped_malformed, 3)

    def test_a_url_is_never_constructed(self):
        self.assertIsNone(self.scraper.parse_job_listing(_item(url='')))
        self.assertIsNone(self.scraper.parse_job_listing(_item(url='not a url')))

    def test_missing_enrichment_leaves_type_unknown_not_full_time(self):
        job = self.scraper.parse_job_listing(_item(enrichment=None))
        self.assertIsNotNone(job)
        self.assertIsNone(job['job_type'])

    def test_non_dict_rows_are_counted_not_crashed_on(self):
        self.assertIsNone(self.scraper.parse_job_listing('garbage'))
        self.assertEqual(self.scraper.skipped_malformed, 1)

    def test_strip_tracking_only_removes_utm(self):
        self.assertEqual(
            strip_tracking('https://jobs.lever.co/x/abc?utm_source=freehire.me&lever-via=1'),
            'https://jobs.lever.co/x/abc?lever-via=1')
        self.assertIsNone(strip_tracking('javascript:alert(1)'))


# ---------------------------------------------------------------------------
# Dates — Freehire's first sighting is never a posting date
# ---------------------------------------------------------------------------
class DateTests(unittest.TestCase):
    def setUp(self):
        self.scraper = _scraper()

    def test_consistent_posted_at_becomes_date_posted_with_its_own_origin(self):
        posted = _ago(hours=8)
        job = self.scraper.parse_job_listing(_item(posted=posted, created=_ago(hours=6)))
        self.assertEqual(job['date_posted'].replace(microsecond=0),
                         posted.replace(microsecond=0))
        self.assertEqual(job['date_posted_origin'], 'freehire_posted')

    def test_first_recorded_time_is_stored_separately(self):
        created = _ago(hours=6)
        job = self.scraper.parse_job_listing(_item(created=created))
        self.assertEqual(job['source_first_seen_at'].replace(microsecond=0),
                         created.replace(microsecond=0))

    def test_created_at_never_stands_in_for_a_missing_posting_date(self):
        job = self.scraper.parse_job_listing(_item(posted=None, created=_ago(hours=1)))
        self.assertIsNone(job['date_posted'])
        self.assertEqual(job['date_posted_origin'], 'unknown')
        self.assertIsNotNone(job['source_first_seen_at'])

    def test_restated_date_after_first_sighting_is_dropped(self):
        # The live Formlabs case: Freehire recorded it 2026-10-07 and the
        # board said "posted 2026-10-09". That date was restated on re-crawl.
        job = self.scraper.parse_job_listing(
            _item(created=_ago(days=2), posted=_ago(hours=2)))
        self.assertIsNone(job['date_posted'])
        self.assertEqual(job['date_posted_origin'], 'unknown')
        self.assertEqual(self.scraper.dates_rejected, 1)

    def test_crawl_time_stand_in_is_not_a_posting_date(self):
        # Live 2026-10-09: Paycom / Zoho Recruit rows carried posted_at equal
        # to Freehire's own created_at, to the second.
        same = _ago(days=4)
        for gap in (0, 30, 59):
            with self.subTest(gap=gap):
                posted, origin = trusted_posting_date({
                    'posted_at': _iso(same - timedelta(seconds=gap)),
                    'created_at': _iso(same)})
                self.assertIsNone(posted)
                self.assertEqual(origin, 'unknown')
        # Eight minutes earlier (the closest genuine Greenhouse date seen).
        posted, origin = trusted_posting_date({
            'posted_at': _iso(same - timedelta(minutes=8)), 'created_at': _iso(same)})
        self.assertEqual(origin, 'freehire_posted')

    def test_fake_freshness_flag_drops_the_date(self):
        job = self.scraper.parse_job_listing(_item(reality={'fake_freshness': True}))
        self.assertIsNone(job['date_posted'])

    def test_future_date_is_dropped(self):
        posted, origin = trusted_posting_date(
            {'posted_at': _iso(_ago(days=-3)), 'created_at': _iso(_ago(days=-2))})
        self.assertIsNone(posted)
        self.assertEqual(origin, 'unknown')

    def test_unparseable_or_uncheckable_dates_are_unknown(self):
        self.assertEqual(trusted_posting_date({'posted_at': 'yesterday'}),
                         (None, 'unknown'))
        self.assertEqual(trusted_posting_date({'posted_at': _iso(_ago(days=1))}),
                         (None, 'unknown'))

    def test_stale_posting_stays_stale(self):
        from services.maintenance import live_freshness
        job = self.scraper.parse_job_listing(
            _item(posted=_ago(days=40), created=_ago(hours=3)))
        self.assertEqual(job['date_posted_origin'], 'freehire_posted')
        hours, bucket = live_freshness(job['date_posted'])
        self.assertGreater(hours, 24 * 30)
        self.assertNotIn(bucket, ('hot', 'fresh', 'recent'))


# ---------------------------------------------------------------------------
# Filtering
# ---------------------------------------------------------------------------
class FilterTests(unittest.TestCase):
    def setUp(self):
        self.scraper = _scraper()

    def test_explicit_non_full_time_types_are_excluded(self):
        for kind in EXCLUDED_EMPLOYMENT_TYPES:
            with self.subTest(kind=kind):
                self.assertIsNone(self.scraper.parse_job_listing(
                    _item(enrichment={'employment_type': kind})))
        self.assertEqual(self.scraper.skipped_employment_type,
                         len(EXCLUDED_EMPLOYMENT_TYPES))

    def test_closed_postings_are_skipped(self):
        self.assertIsNone(self.scraper.parse_job_listing(
            _item(closed_at=_iso(_ago(hours=1)))))

    def test_aggregator_copies_are_skipped_by_default(self):
        for upstream in ('adzuna', 'himalayas', 'whatjobs-uk'):
            with self.subTest(upstream=upstream):
                self.assertTrue(is_aggregator_upstream(upstream))
                self.assertIsNone(self.scraper.parse_job_listing(_item(source=upstream)))
        self.assertEqual(self.scraper.skipped_aggregator, 3)
        for upstream in ('greenhouse', 'workday', 'icims', None):
            self.assertFalse(is_aggregator_upstream(upstream))

    def test_aggregator_copies_can_be_opted_in(self):
        scraper = _scraper(FREEHIRE_INCLUDE_AGGREGATOR_COPIES=True)
        self.assertIsNotNone(scraper.parse_job_listing(_item(source='adzuna')))

    def test_needs_both_us_geography_and_no_foreign_evidence(self):
        self.assertIsNone(self.scraper.parse_job_listing(_item(countries=['ca'])))
        self.assertIsNone(self.scraper.parse_job_listing(_item(countries=[])))
        self.assertIsNone(self.scraper.parse_job_listing(
            _item(countries=['us', 'ca'], location='Toronto, Ontario')))
        self.assertIsNone(self.scraper.parse_job_listing(
            _item(countries=['us'], location='Remote - Spain')))
        self.assertIsNotNone(self.scraper.parse_job_listing(
            _item(countries=['us'], location='Vancouver, WA')))
        self.assertEqual(self.scraper.skipped_non_us, 4)

    def test_a_second_country_needs_a_spelled_out_us_marker(self):
        # Live rows from 2026-10-09.
        self.assertIsNone(self.scraper.parse_job_listing(
            _item(countries=['nl', 'us'], location='Amsterdam, NH, nl')))
        self.assertIsNone(self.scraper.parse_job_listing(
            _item(countries=['ph', 'us'], location='Boston, Philippines')))
        self.assertIsNotNone(self.scraper.parse_job_listing(
            _item(countries=['ca', 'us'], location='Toronto, Canada; New York, NY')))
        self.assertIsNotNone(self.scraper.parse_job_listing(
            _item(countries=['ca', 'us'], location='Remote in USA, Remote in Canada')))
        self.assertEqual(self.scraper.skipped_ambiguous_country, 1)

    def test_request_filters(self):
        params = self.scraper.build_params('Data Engineer')
        keys = [k for k, _ in params]
        values = dict(params)
        self.assertEqual(values['q'], '"Data Engineer"')
        self.assertEqual(values['q_fields'], 'title')
        self.assertEqual(values['countries'], 'us')
        self.assertLessEqual(int(values['limit']), 100)
        self.assertEqual(values['open_within_days'], 14)
        # Unknown sponsorship must not be filtered away, and an unclassified
        # employment type must not be either.
        self.assertNotIn('visa_sponsorship', keys)
        self.assertNotIn('employment_type', keys)
        self.assertEqual(
            sorted(v for k, v in params if k == 'employment_type_exclude'),
            sorted(EXCLUDED_EMPLOYMENT_TYPES))
        # No credentials are invented.
        self.assertNotIn('api_key', keys)
        self.assertNotIn('Authorization', self.scraper.session.headers)


# ---------------------------------------------------------------------------
# HTTP: bounded volume, retries and failures
# ---------------------------------------------------------------------------
class HttpTests(unittest.TestCase):
    def test_one_request_per_term_capped_and_deduped_by_slug(self):
        terms = [f'Term {i}' for i in range(12)]
        same = _item()
        responses = [_page(same) for _ in terms]
        scraper = _scraper(responses, FREEHIRE_MAX_QUERIES=8)
        jobs = scraper.scrape(keywords=terms + ['term 0'])
        self.assertEqual(scraper.requests_made, 8)
        self.assertEqual(len(jobs), 1)
        self.assertTrue(all(c['timeout'] == scraper.timeout for c in scraper.session.calls))

    def test_retries_server_errors_with_backoff_then_succeeds(self):
        scraper = _scraper([FakeResponse(503), FakeResponse(429, headers={'Retry-After': '7'}),
                            _page(_item())])
        jobs = scraper.scrape(keywords=['Data Engineer'])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(scraper.requests_made, 3)
        self.assertEqual(scraper.sleeps, [2.0, 7.0])   # backoff, then Retry-After

    def test_backoff_is_capped(self):
        scraper = _scraper([FakeResponse(429, headers={'Retry-After': '9999'}),
                            _page()])
        scraper.scrape(keywords=['x'])
        self.assertEqual(scraper.sleeps, [scraper.max_backoff])

    def test_client_errors_are_not_retried(self):
        scraper = _scraper([FakeResponse(400, {'error': 'bad'})])
        with self.assertRaises(RuntimeError):
            scraper.scrape(keywords=['Data Engineer'])
        self.assertEqual(scraper.requests_made, 1)

    def test_timeouts_are_retried_a_bounded_number_of_times(self):
        scraper = _scraper([requests.Timeout('slow')] * 10)
        with self.assertRaises(RuntimeError):
            scraper.scrape(keywords=['Data Engineer'])
        self.assertEqual(scraper.requests_made, 1 + scraper.max_retries)

    def test_one_failing_term_does_not_stop_the_others(self):
        failing = [FakeResponse(503)] * (1 + 2)
        scraper = _scraper(failing + [_page(_item())])
        jobs = scraper.scrape(keywords=['Data Engineer', 'Data Analyst'])
        self.assertEqual(len(jobs), 1)
        self.assertEqual(scraper.queries_failed, 1)
        self.assertIn('1 of 2 queries failed', scraper.failure_message())

    def test_non_json_body_is_a_failure_not_a_crash(self):
        scraper = _scraper([FakeResponse(200, ValueError('html'))])
        with self.assertRaises(RuntimeError):
            scraper.scrape(keywords=['Data Engineer'])

    def test_every_listing_is_accounted_for_exactly_once(self):
        items = [
            _item(),                                                  # kept
            _item(public_slug='agg', source='adzuna'),                # aggregator
            _item(public_slug='ca', countries=['ca']),                # non-US
            _item(public_slug='nl', countries=['nl', 'us'],
                  location='Amsterdam, NH, nl'),                      # ambiguous
            _item(public_slug='int', enrichment={'employment_type': 'internship'}),
            _item(public_slug='shut', closed_at=_iso(_ago(hours=1))),
            _item(public_slug=None),                                  # malformed
        ]
        # The second term returns the kept listing again.
        scraper = _scraper([_page(*items), _page(_item())])
        jobs = scraper.scrape(keywords=['Data Engineer', 'Data Analyst'])
        h = scraper.health_summary()
        accounted = (len(jobs) + h['duplicate_listings'] + h['skipped_aggregator_copy']
                     + h['skipped_non_us'] + h['skipped_ambiguous_country']
                     + h['skipped_employment_type'] + h['skipped_closed']
                     + h['skipped_malformed'])
        self.assertEqual(h['listings_seen'], 8)
        self.assertEqual(accounted, h['listings_seen'])
        self.assertEqual(h['duplicate_listings'], 1)

    def test_retries_are_counted(self):
        scraper = _scraper([FakeResponse(503), _page(_item())])
        scraper.scrape(keywords=['Data Engineer'])
        self.assertEqual(scraper.health_summary()['retries'], 1)

    def test_no_terms_means_no_requests(self):
        scraper = _scraper()
        self.assertEqual(scraper.search_jobs(''), [])
        self.assertEqual(scraper.requests_made, 0)


# ---------------------------------------------------------------------------
# Scoring neutrality and dedupe ranking
# ---------------------------------------------------------------------------
class RankingNeutralityTests(unittest.TestCase):
    def test_trust_equals_the_unknown_source_default(self):
        self.assertEqual(Config.SOURCE_TRUST['freehire'], 0.6)

    def test_every_employer_source_outranks_freehire(self):
        for source in ('greenhouse', 'lever', 'ashby', 'smartrecruiters', 'ats',
                       'workday', 'github_newgrad'):
            self.assertGreater(source_rank(source), source_rank('freehire'), source)
        self.assertFalse(prefer('greenhouse', 'freehire'))
        # The employer link beats an aggregator redirect.
        self.assertTrue(prefer('adzuna', 'freehire'))

    def test_discovery_treats_it_as_an_aggregator(self):
        from services.discovery_score import source_directness_score
        self.assertEqual(source_directness_score('freehire')[0],
                         source_directness_score('adzuna')[0])

    def test_workday_requisition_identity(self):
        from services.dedupe import workday_requisition_key as key
        base = ('https://hpe.wd5.myworkdayjobs.com/{site}/job/Dallas-Texas-United-'
                'States-of-America/Site-Reliability-Engineer-I---Sales-Operations_{req}')
        # One requisition on two career sites (live, 2026-10-09).
        self.assertEqual(key(base.format(site='WFMathpe', req='1203341')),
                         key(base.format(site='Jobsathpe', req='1203341-1')))
        # Different requisitions at one employer stay different.
        self.assertNotEqual(
            key('https://ffive.wd5.myworkdayjobs.com/f5jobs/job/Reston/SRE-II_RP1038765'),
            key('https://ffive.wd5.myworkdayjobs.com/f5jobs/job/Seattle/SRE_RP1038966'))
        # Same requisition number at a different tenant is a different job.
        self.assertNotEqual(key(base.format(site='x', req='1203341')),
                            key('https://acme.wd1.myworkdayjobs.com/x/job/y/z_1203341'))
        for url in ('https://boards.greenhouse.io/acme/jobs/1', '', None,
                    'https://hpe.wd5.myworkdayjobs.com/WFMathpe'):
            self.assertIsNone(key(url))

    def test_greenhouse_board_hosts_compare_equal(self):
        self.assertEqual(
            normalize_url('https://job-boards.greenhouse.io/acme/jobs/1?gh_jid=1'),
            normalize_url('https://boards.greenhouse.io/acme/jobs/1?utm_source=freehire.me'))

    def test_registered_once_and_in_the_scheduled_run(self):
        from services import source_health
        self.assertIn('freehire', Config.DAILY_SOURCES)
        self.assertEqual(Config.SOURCE_REGISTRY['freehire']['enable_flag'], 'ENABLE_FREEHIRE')
        self.assertEqual(Config.SCHEDULE_INTERVAL_HOURS, 7.0)
        self.assertTrue(source_health.source_status('freehire')['enabled'])
        original = Config.ENABLE_FREEHIRE
        Config.ENABLE_FREEHIRE = False
        try:
            status = source_health.source_status('freehire')
        finally:
            Config.ENABLE_FREEHIRE = original
        self.assertFalse(status['enabled'])
        self.assertIn('ENABLE_FREEHIRE', status['reason'])


# ---------------------------------------------------------------------------
# Merge rules (no database: the real routine on a stand-in row)
# ---------------------------------------------------------------------------
class StoredJob:
    def __init__(self, **kwargs):
        self.id = 1
        self.source = kwargs.get('source', 'greenhouse')
        self.first_seen = kwargs.get('first_seen', _ago(days=5))
        self.last_seen = self.first_seen
        self.date_scraped = self.first_seen
        self.date_posted = kwargs.get('date_posted')
        self.date_posted_origin = kwargs.get('date_posted_origin')
        self.source_updated_at = None
        self.source_list = None
        self.source_count = 1
        self.alt_source_urls = None
        self.job_url = 'https://job-boards.greenhouse.io/acme/jobs/8262437'
        self.source_url = self.job_url
        self.application_url = self.job_url
        self.application_url_status = kwargs.get('application_url_status', 'verified')
        self.external_id = '8262437'
        self.description = 'x' * 3000
        self.description_partial = False
        self.possible_repost = False
        self.freshness_hours = None
        self.freshness_bucket = None
        self.is_expired = False
        self.source_first_seen_at = None
        self.source_upstream = None
        self.source_upstream_id = None


def _merge(existing, job_data):
    from scrapers.job_scraper_manager import JobScraperManager
    manager = JobScraperManager.__new__(JobScraperManager)
    JobScraperManager._merge_duplicate(manager, existing, job_data, 'freehire')
    return existing


class MergeTests(unittest.TestCase):
    def _freehire_row(self, **item):
        return _scraper().parse_job_listing(_item(**item))

    def test_employer_row_keeps_its_source_url_and_verified_link(self):
        existing = StoredJob()
        first_seen = existing.first_seen
        _merge(existing, self._freehire_row())
        self.assertEqual(existing.source, 'greenhouse')
        self.assertEqual(existing.application_url,
                         'https://job-boards.greenhouse.io/acme/jobs/8262437')
        self.assertEqual(existing.application_url_status, 'verified')
        self.assertEqual(existing.first_seen, first_seen)
        self.assertEqual(existing.date_scraped, first_seen)
        self.assertIn('freehire', existing.source_list)
        self.assertEqual(existing.source_count, 2)
        self.assertEqual(existing.source_upstream, 'greenhouse')
        self.assertIsNotNone(existing.source_first_seen_at)

    def test_a_relayed_date_never_makes_a_known_older_date_newer(self):
        old = _ago(days=40)
        existing = StoredJob(date_posted=old, date_posted_origin='greenhouse_first_published')
        _merge(existing, self._freehire_row(posted=_ago(hours=8), created=_ago(hours=6)))
        self.assertEqual(existing.date_posted, old)
        self.assertEqual(existing.date_posted_origin, 'greenhouse_first_published')
        self.assertFalse(existing.possible_repost)

    def test_a_relayed_date_may_fill_an_unknown_one(self):
        existing = StoredJob(date_posted=None)
        _merge(existing, self._freehire_row())
        self.assertIsNotNone(existing.date_posted)
        self.assertEqual(existing.date_posted_origin, 'freehire_posted')

    def test_a_preview_copied_into_another_sources_row_stays_a_preview(self):
        existing = StoredJob(source='github_newgrad')
        existing.description = 'Category: Data'          # a GitHub stub
        existing.description_source = None
        existing.description_fetched_at = None
        _merge(existing, self._freehire_row())
        self.assertEqual(existing.source, 'github_newgrad')
        self.assertEqual(existing.description_source, 'freehire_preview')
        self.assertTrue(enrichment.is_relayed_preview(existing))
        self.assertTrue(enrichment.needs_enrichment(existing))

    def test_aggregator_row_is_upgraded_to_the_employer_link_but_unverified(self):
        existing = StoredJob(source='adzuna', application_url_status='verified')
        existing.job_url = existing.application_url = 'https://www.adzuna.com/land/ad/1'
        _merge(existing, self._freehire_row())
        self.assertEqual(existing.source, 'freehire')
        self.assertTrue(existing.application_url.startswith('https://boards.greenhouse.io/'))
        # A new link has not been checked yet; Apply must not carry over.
        # ('unknown' is the UI's "Not checked yet"; 'unverified' would claim
        # we tried and failed to reach it.)
        self.assertEqual(existing.application_url_status, 'unknown')


# ---------------------------------------------------------------------------
# Enrichment and the Apply gate
# ---------------------------------------------------------------------------
class EnrichJob:
    def __init__(self, **kwargs):
        self.id = 7
        self.title = kwargs.get('title', 'Data Engineer')
        self.location = 'Somerville, MA'
        self.source = kwargs.get('source', 'freehire')
        self.description = kwargs.get('description', 'Preview text. ' * 70)
        self.description_partial = kwargs.get('description_partial', True)
        self.description_source = kwargs.get('description_source', 'freehire_preview')
        self.description_fetched_at = None
        self.application_url = kwargs.get(
            'application_url', 'https://boards.greenhouse.io/acme/jobs/8262437?gh_jid=8262437')
        self.job_url = self.application_url
        self.application_url_status = 'unverified'
        self.application_url_checked_at = None
        self.last_verified_at = None
        self.verification_status = 'unverified'
        self.date_posted = kwargs.get('date_posted')
        self.date_posted_origin = kwargs.get('date_posted_origin', 'unknown')
        self.source_upstream = kwargs.get('source_upstream', 'greenhouse')
        self.source_upstream_id = kwargs.get('source_upstream_id', 'acme:8262437')


class AtsSession:
    def __init__(self, payload, status=200):
        self.payload, self.status, self.requested = payload, status, []

    def get(self, url, **kwargs):
        self.requested.append(url)
        return FakeResponse(self.status, self.payload)

    post = get


FULL_TEXT = 'Full employer posting. Entry-level, 0-2 years. ' * 60


class EnrichmentTests(unittest.TestCase):
    def test_freehire_preview_is_an_enrichment_candidate(self):
        job = EnrichJob()
        self.assertGreater(len(job.description), Config.MIN_DESCRIPTION_CHARS)
        self.assertTrue(enrichment.needs_enrichment(job))

    def test_other_partial_sources_are_unaffected(self):
        self.assertFalse(enrichment.needs_enrichment(
            EnrichJob(source='github_newgrad', description_source=None)))

    def test_enrichment_through_the_apply_url_verifies_it(self):
        job = EnrichJob()
        published = _ago(days=20)
        result = enrichment.enrich_job(job, AtsSession(
            {'content': FULL_TEXT, 'title': 'Data Engineer',
             'first_published': _iso(published)}))
        self.assertEqual(result['status'], enrichment.ENRICHED)
        self.assertEqual(result['via'], 'apply_url')
        self.assertEqual(job.application_url_status, 'verified')
        self.assertEqual(job.description_source, 'greenhouse')
        self.assertFalse(job.description_partial)
        # The employer's create-time replaces an unknown date.
        self.assertEqual(job.date_posted_origin, 'greenhouse_first_published')
        self.assertFalse(enrichment.needs_enrichment(job))

    def test_upstream_reference_reads_the_posting_but_does_not_verify_the_link(self):
        job = EnrichJob(application_url=(
            'https://careers.acme.example/job/8262437/apply/?gh_jid=8262437'))
        self.assertIsNone(enrichment.identify(job.application_url))
        session = AtsSession({'content': FULL_TEXT, 'title': 'Data Engineer',
                              'first_published': _iso(_ago(days=3))})
        result = enrichment.enrich_job(job, session)
        self.assertEqual(result['status'], enrichment.ENRICHED)
        self.assertEqual(result['via'], 'upstream_reference')
        self.assertIn('boards-api.greenhouse.io/v1/boards/acme/jobs/8262437',
                      session.requested[0])
        self.assertEqual(job.description, FULL_TEXT.strip())
        # The career-site link was never fetched, so it is not verified.
        self.assertEqual(job.application_url_status, 'unverified')

    def test_upstream_reference_for_a_different_posting_is_refused(self):
        job = EnrichJob(application_url='https://careers.acme.example/job/1')
        before = job.description
        result = enrichment.enrich_job(job, AtsSession(
            {'content': FULL_TEXT, 'title': 'Senior Staff Accountant'}))
        self.assertEqual(result['status'], enrichment.UNSUPPORTED)
        self.assertEqual(job.description, before)

    def test_preview_read_but_not_longer_is_not_refetched_forever(self):
        job = EnrichJob(application_url='https://careers.acme.example/job/1')
        result = enrichment.enrich_job(job, AtsSession(
            {'content': 'short', 'title': 'Data Engineer'}))
        self.assertEqual(result['status'], enrichment.UNCHANGED)
        self.assertEqual(job.application_url_status, 'unverified')
        self.assertFalse(enrichment.needs_enrichment(job))

    def test_a_board_failure_changes_nothing(self):
        job = EnrichJob()
        result = enrichment.enrich_job(job, AtsSession({}, status=503))
        self.assertEqual(result['status'], enrichment.FAILED)
        self.assertEqual(job.application_url_status, 'unverified')


# ---------------------------------------------------------------------------
# Ranking: a relayed preview is held at REVIEW, the number is untouched
# ---------------------------------------------------------------------------
class PreviewClampTests(unittest.TestCase):
    def _score(self, **overrides):
        from services.ranking import score_job
        job = _scraper().parse_job_listing(_item(
            description='<p>' + ('Entry-level data engineer building Python, '
                                 'SQL, dbt and Airflow pipelines on Snowflake '
                                 'and AWS. New graduates welcome. ') * 25 + '</p>'))
        job.update(overrides)
        return score_job(job)

    def test_preview_band_is_review_but_score_is_unchanged(self):
        preview = self._score()
        # Same row once the employer text was read — only the preview state
        # differs (description_partial feeds quality and is held constant).
        assessed = self._score(description_fetched_at=_ago(minutes=1))
        self.assertEqual(preview['application_recommendation'], 'REVIEW')
        self.assertEqual(preview['application_priority_score'],
                         assessed['application_priority_score'])
        self.assertEqual(preview['candidate_match_score'],
                         assessed['candidate_match_score'])
        self.assertEqual(preview['final_score'], assessed['final_score'])

    def test_clamp_lifts_once_the_employer_posting_was_read(self):
        assessed = self._score(description_source='greenhouse',
                               description_partial=False)
        checks = assessed['eligibility']['checks']
        self.assertNotIn('description', checks)
        # Still REVIEW, but now for what the posting does not say
        # (sponsorship, timing), not because only a preview was read.
        self.assertEqual(assessed['application_recommendation'], 'REVIEW')
        self.assertEqual(checks['authorization']['status'], 'unknown')

    def test_other_sources_are_not_clamped_by_this_rule(self):
        from services.enrichment import is_relayed_preview
        self.assertFalse(is_relayed_preview({'source': 'github_newgrad',
                                             'description_partial': True}))
        self.assertFalse(is_relayed_preview({'source': 'freehire',
                                             'description_source': 'greenhouse'}))


class EnrichBatchTests(unittest.TestCase):
    def test_changed_rows_are_reported_for_rescoring(self):
        class Session:
            def commit(self):
                pass

        job = EnrichJob()
        stats = enrichment.enrich_jobs(
            Session(), None, jobs=[job],
            session=AtsSession({'content': FULL_TEXT, 'title': 'Data Engineer'}))
        self.assertEqual(stats['enriched'], 1)
        self.assertEqual(stats['changed_ids'], [7])


# ---------------------------------------------------------------------------
# Database: dedupe against other sources, storage, failure isolation, Apply
# ---------------------------------------------------------------------------
class DatabaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from backend.app import app, db
        cls.app, cls.db = app, db
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()

    @classmethod
    def tearDownClass(cls):
        cls.db.session.rollback()
        cls.ctx.pop()

    def setUp(self):
        self._clear()

    def tearDown(self):
        self.db.session.rollback()
        self._clear()

    def _clear(self):
        from backend.models import Job, SearchRun, SourceRun
        for job in Job.query.filter(Job.company == TAG).all():
            self.db.session.delete(job)
        for run in SearchRun.query.filter(SearchRun.trigger == 'freehire-test').all():
            SourceRun.query.filter_by(search_run_id=run.id).delete()
            self.db.session.delete(run)
        self.db.session.commit()

    def _manager(self, freehire=None, others=None):
        from scrapers.job_scraper_manager import JobScraperManager
        manager = JobScraperManager(self.db.session, min_match_score=0)
        manager.scrapers = {'freehire': freehire or _scraper(), **(others or {})}
        return manager

    def _store_greenhouse_row(self):
        from backend.models import Job
        job = Job(title='Data Engineer', company=TAG, location='Somerville, MA',
                  source='greenhouse', external_id='8262437',
                  job_url='https://job-boards.greenhouse.io/acme/jobs/8262437',
                  application_url='https://job-boards.greenhouse.io/acme/jobs/8262437',
                  application_url_status='verified', description='x' * 3000,
                  first_seen=_ago(days=3), last_seen=_ago(days=3),
                  date_scraped=_ago(days=3))
        self.db.session.add(job)
        self.db.session.commit()
        return job

    def test_finds_the_employer_row_by_canonical_url(self):
        stored = self._store_greenhouse_row()
        row = _scraper().parse_job_listing(_item(company='Some Other Spelling'))
        self.assertEqual(self._manager()._job_exists('freehire', row).id, stored.id)

    def test_finds_the_employer_row_by_company_title_location(self):
        stored = self._store_greenhouse_row()
        row = _scraper().parse_job_listing(
            _item(url='https://careers.acme.example/job/8262437/?gh_jid=8262437'))
        self.assertEqual(self._manager()._job_exists('freehire', row).id, stored.id)

    def test_same_workday_requisition_on_another_site_is_a_duplicate(self):
        manager = self._manager()
        first = _scraper().parse_job_listing(_item(
            public_slug='hpe-a', company='hpe', title='Site Reliability Engineer I',
            location='Dallas, Texas', source='workday',
            url=f'https://hpe.wd5.myworkdayjobs.com/WFMathpe/job/Dallas/SRE-I_{TAG}1203341'))
        job = manager._create_job_from_data(first, 'freehire')
        job.company = TAG
        self.db.session.add(job)
        self.db.session.commit()
        second = _scraper().parse_job_listing(_item(
            public_slug='hpe-b', company='Hewlett Packard Enterprise',
            title='Site Reliability Engineer I', location='Dallas, Texas', source='workday',
            url=f'https://hpe.wd5.myworkdayjobs.com/Jobsathpe/job/Dallas/SRE-I_{TAG}1203341-1'))
        self.assertEqual(manager._job_exists('freehire', second).id, job.id)

    def test_rediscovery_by_freehire_id(self):
        from backend.models import Job
        manager = self._manager()
        row = _scraper().parse_job_listing(_item())
        job = manager._create_job_from_data(row, 'freehire')
        self.db.session.add(job)
        self.db.session.commit()
        again = _scraper().parse_job_listing(_item(url='https://elsewhere.example/x'))
        self.assertEqual(manager._job_exists('freehire', again).id, job.id)
        self.assertEqual(Job.query.filter_by(company=TAG).count(), 1)

    def test_stored_row_keeps_four_clocks_apart_and_apply_disabled(self):
        manager = self._manager()
        created = _ago(days=2)
        row = _scraper().parse_job_listing(_item(created=created, posted=_ago(hours=1)))
        job = manager._create_job_from_data(row, 'freehire')
        self.db.session.add(job)
        self.db.session.commit()
        self.assertIsNone(job.date_posted)                    # restated: dropped
        self.assertEqual(job.date_posted_origin, 'unknown')
        self.assertEqual(job.source, 'freehire')
        self.assertEqual(job.external_id, 'data-engineer-acme-3idxkwwu')
        self.assertEqual(job.source_upstream_id, 'acme:8262437')
        # Our first_seen is now, not Freehire's.
        self.assertGreater(job.first_seen.replace(tzinfo=timezone.utc), _ago(minutes=5))
        self.assertLess(job.source_first_seen_at.replace(tzinfo=timezone.utc), _ago(days=1))
        data = job.to_dict()
        self.assertEqual(data['application_url_status'], 'unknown')
        self.assertFalse(data['can_apply'])
        self.assertEqual(data['date_posted_origin'], 'unknown')
        self.assertEqual(data['source_upstream'], 'greenhouse')
        self.assertNotEqual(job.live_lifecycle_status(), 'ACTIVE')

        # A verified link alone no longer enables Apply: the eligibility gate
        # must also say `ready`, and a preview with unknown sponsorship and
        # timing is not.
        job.application_url_status = 'verified'
        data = job.to_dict()
        self.assertFalse(data['can_apply'])
        self.assertEqual(data['can_apply_label'], 'Review before applying')

    def test_outage_is_reported_failed_and_does_not_stop_other_sources(self):
        from services import source_health

        class OtherSource:
            source_name = 'remoteok'

            def search_jobs(self, *args, **kwargs):
                return []

        down = _scraper([requests.ConnectionError('down')] * 50)
        manager = self._manager(freehire=down, others={'remoteok': OtherSource()})
        # scrape_all ends by rebuilding freshness and lifecycle for the whole
        # table. The suite shares one database, so that would rewrite other
        # modules' rows; it is not what this test is about.
        with mock.patch('services.maintenance.refresh_freshness', return_value={}),                 mock.patch('services.lifecycle.refresh_lifecycle', return_value={}):
            results = manager.scrape_all(sources=['freehire', 'remoteok'],
                                         keywords=['Data Engineer'],
                                         locations=['United States'],
                                         trigger='freehire-test')
        freehire = results['sources']['freehire']
        self.assertEqual(freehire['status'], source_health.STATUS_FAILED)
        self.assertTrue(freehire['errors'])
        self.assertIn('remoteok', results['sources'])
        self.assertNotEqual(results['sources']['remoteok']['status'],
                            source_health.STATUS_FAILED)

    def test_end_to_end_stores_through_the_normal_screens(self):
        from backend.models import Job
        scraper = _scraper([_page(_item(),
                                  _item(public_slug='intern-1', title='Data Engineering Intern',
                                        enrichment={'employment_type': 'internship'}),
                                  _item(public_slug='adz-1', source='adzuna'))])
        manager = self._manager(freehire=scraper)
        result = manager.scrape_source('freehire', ['Data Engineer'], ['United States'])
        self.assertEqual(result['status'], 'success')
        self.assertEqual(result['board_health']['skipped_employment_type'], 1)
        self.assertEqual(result['board_health']['skipped_aggregator_copy'], 1)
        stored = Job.query.filter_by(company=TAG).all()
        self.assertEqual(len(stored), 1)
        self.assertEqual(stored[0].source, 'freehire')
        self.assertNotEqual(stored[0].application_url_status, 'verified')
        # The *stored* band, set by the ingest scoring path, not just the
        # scraper's dict: a preview must persist as REVIEW.
        self.assertEqual(stored[0].description_source, 'freehire_preview')
        self.assertEqual(stored[0].application_recommendation, 'REVIEW')

        # ...and the rescore path (startup task, rescore_all.py, the
        # post-enrichment rescore) must agree. It builds its own payload.
        from services.rescore import rescore_job
        rescore_job(stored[0])
        self.assertEqual(stored[0].application_recommendation, 'REVIEW')
        stored[0].description_fetched_at = _ago(minutes=1)   # employer text read
        from services.enrichment import is_relayed_preview
        self.assertFalse(is_relayed_preview(stored[0]))


if __name__ == '__main__':
    unittest.main()
