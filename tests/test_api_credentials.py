"""Keyed and withdrawn sources must say why they produced nothing.

A rejected key (401/403) or an exhausted quota (429) used to be logged and
swallowed, so the run read as "success, 0 jobs" (#6). Adzuna sends its key in
the query string, which requests echoes into connection errors, so anything
bound for a log or a SourceRun message is redacted. Nothing here touches the
network.
"""

import os
import sys
import unittest
from unittest import mock

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import Config  # noqa: E402
from scrapers.adzuna_scraper import AdzunaScraper  # noqa: E402
from scrapers.foorilla_scraper import USER_AGENT, FoorillaScraper  # noqa: E402
from scrapers.jsearch_scraper import JSearchScraper  # noqa: E402
from services import source_health  # noqa: E402

FAKE_ID, FAKE_KEY = 'fake-app-id-123', 'fake-app-key-secret-456'


def _response(status, payload=None):
    resp = mock.Mock(status_code=status)
    resp.json.return_value = payload or {}
    return resp


class AdzunaFailureTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.multiple(
            Config, ADZUNA_APP_ID=FAKE_ID, ADZUNA_APP_KEY=FAKE_KEY,
            MAX_ADZUNA_CALLS=2, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = mock.patch('scrapers.adzuna_scraper.time.sleep')
        sleep.start()
        self.addCleanup(sleep.stop)
        self.scraper = AdzunaScraper()

    def test_rejected_key_is_a_failure_naming_the_variables(self):
        with mock.patch.object(self.scraper, 'safe_get', return_value=_response(401)):
            self.assertEqual(self.scraper.scrape(keywords=['Data Engineer']), [])
        message = self.scraper.failure_message()
        self.assertIn('HTTP 401', message)
        self.assertIn('ADZUNA_APP_KEY', message)
        self.assertNotIn(FAKE_KEY, message)

    def test_quota_exhausted_is_reported(self):
        with mock.patch.object(self.scraper, 'safe_get', return_value=_response(429)):
            self.scraper.scrape(keywords=['Data Engineer'])
        self.assertIn('quota', self.scraper.failure_message())

    def test_one_good_call_is_not_a_failure(self):
        responses = [_response(200, {'results': []}), _response(429)]
        with mock.patch.object(self.scraper, 'safe_get', side_effect=responses):
            self.scraper.scrape(keywords=['Data Engineer'])
        self.assertIsNone(self.scraper.failure_message())

    def test_key_travels_as_params_and_is_redacted_from_errors(self):
        error = requests.ConnectionError(
            f'Max retries exceeded with url: /v1/api/jobs/us/search/1'
            f'?app_id={FAKE_ID}&app_key={FAKE_KEY}')
        with mock.patch.object(self.scraper, 'safe_get', side_effect=error) as get, \
                self.assertLogs('scrapers.adzuna_scraper', level='WARNING') as logs:
            self.scraper.scrape(keywords=['Data Engineer'])
        url = get.call_args.args[0]
        self.assertNotIn(FAKE_KEY, url)
        self.assertEqual(get.call_args.kwargs['params']['app_key'], FAKE_KEY)
        self.assertNotIn(FAKE_KEY, self.scraper.failure_message())
        self.assertNotIn(FAKE_KEY, '\n'.join(logs.output))


class JSearchFailureTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.multiple(
            Config, JSEARCH_API_KEY=FAKE_KEY, MAX_JSEARCH_CALLS=2,
            JSEARCH_QUERIES=['data engineer in United States'], create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = mock.patch('scrapers.jsearch_scraper.time.sleep')
        sleep.start()
        self.addCleanup(sleep.stop)
        self.scraper = JSearchScraper()

    def test_unsubscribed_key_is_a_failure_naming_the_variable(self):
        with mock.patch.object(self.scraper, 'safe_get', return_value=_response(403)):
            self.scraper.scrape()
        message = self.scraper.failure_message()
        self.assertIn('HTTP 403', message)
        self.assertIn('JSEARCH_API_KEY', message)

    def test_error_text_is_redacted(self):
        with mock.patch.object(self.scraper, 'safe_get',
                               side_effect=RuntimeError(f'bad header {FAKE_KEY}')):
            self.scraper.scrape()
        self.assertNotIn(FAKE_KEY, self.scraper.failure_message())


class JSearchV5RequestTests(unittest.TestCase):
    """v5 serves /search-v2: no `page`, a `country`, listings read by shape."""

    def setUp(self):
        patcher = mock.patch.multiple(
            Config, JSEARCH_API_KEY=FAKE_KEY, MAX_JSEARCH_CALLS=5, create=True)
        patcher.start()
        self.addCleanup(patcher.stop)
        sleep = mock.patch('scrapers.jsearch_scraper.time.sleep')
        sleep.start()
        self.addCleanup(sleep.stop)
        self.scraper = JSearchScraper()

    def _fetch(self, payload, query='Data Engineer in Boston, MA, USA'):
        with mock.patch.object(self.scraper, 'safe_get',
                               return_value=_response(200, payload)) as get:
            jobs = self.scraper._fetch(query)
        return jobs, get.call_args

    def test_request_matches_v5(self):
        _, call = self._fetch({'status': 'OK', 'data': []})
        self.assertTrue(call.args[0].endswith('/search-v2'))
        params = call.kwargs['params']
        self.assertNotIn('page', params)
        self.assertEqual((params['num_pages'], params['country']), ('1', 'us'))
        _, call = self._fetch({'data': []}, query='Data Engineer in Bangalore, India')
        self.assertEqual(call.kwargs['params']['country'], 'in')

    def test_listings_under_data_or_data_jobs(self):
        job = {'job_id': 'x1', 'job_title': 'Data Engineer', 'employer_name': 'Acme',
               'job_apply_link': 'https://acme.example/jobs/1', 'job_country': 'US'}
        for payload in ({'data': [job]}, {'data': {'jobs': [job]}}):
            jobs, _ = self._fetch(payload)
            self.assertEqual([j['title'] for j in jobs], ['Data Engineer'])
        self.assertIsNone(self.scraper.failure_message())

    def test_unknown_shape_and_provider_error_are_failures(self):
        self._fetch({'status': 'OK', 'results': []})
        self.assertIn('unrecognised response shape', self.scraper.failure_message())
        self.scraper.reset_counters()
        self._fetch({'status': 'ERROR', 'error': {'message': f'bad key {FAKE_KEY}'}})
        message = self.scraper.failure_message()
        self.assertIn('provider error', message)
        self.assertNotIn(FAKE_KEY, message)


class SearchScopeTests(unittest.TestCase):
    def test_adzuna_link_does_not_carry_the_app_id(self):
        from scrapers.adzuna_scraper import strip_tracking
        url = (f'https://www.adzuna.com/land/ad/5012345678?se=abc&utm_medium=api'
               f'&utm_source={FAKE_ID}&v=XYZ')
        cleaned = strip_tracking(url)
        self.assertNotIn(FAKE_ID, cleaned)
        self.assertEqual(cleaned, 'https://www.adzuna.com/land/ad/5012345678?se=abc&v=XYZ')

    def test_searches_are_us_full_time_only(self):
        self.assertEqual(Config.ADZUNA_LOCATIONS_IN, [])
        for query in Config.JSEARCH_QUERIES:
            self.assertNotIn('india', query.lower())
            self.assertNotIn('intern', query.lower())


class SourceAvailabilityTests(unittest.TestCase):
    def test_retired_api_is_disabled_with_a_reason(self):
        with mock.patch.object(Config, 'ENABLE_THEMUSE', True):
            status = source_health.source_status('themuse')
        self.assertFalse(status['enabled'])
        self.assertIn('retired', status['reason'])

    def test_foorilla_does_not_pose_as_a_browser(self):
        ua = FoorillaScraper().session.headers['User-Agent']
        self.assertEqual(ua, USER_AGENT)
        self.assertNotIn('Mozilla', ua)


class SourcesPageLabelTests(unittest.TestCase):
    """A missing optional key is "Not configured" with what to do about it; a
    switch turned off or a retired API stays "Disabled"."""

    def test_labels(self):
        from backend.app import app
        with mock.patch.multiple(Config, ADZUNA_APP_ID='', ADZUNA_APP_KEY='',
                                 JSEARCH_API_KEY='', ENABLE_ADZUNA=True,
                                 ENABLE_JSEARCH=True):
            rows = app.test_client().get('/api/sources/metrics').get_json()
        rows = rows if isinstance(rows, list) else rows['sources']
        by = {r['source']: r for r in rows}
        for name, keys in (('adzuna', ('ADZUNA_APP_ID', 'ADZUNA_APP_KEY')),
                           ('jsearch', ('JSEARCH_API_KEY',))):
            self.assertEqual(by[name]['health'], 'Not configured')
            for key in keys:
                self.assertIn(key, by[name]['disabled_reason'])
            self.assertIn('.env', by[name]['disabled_reason'])
            self.assertTrue(by[name]['signup_url'])
        self.assertEqual(by['themuse']['health'], 'Disabled')
        self.assertEqual(by['nuworks']['health'], 'Disabled')


class ScheduledExclusionTests(unittest.TestCase):
    """SCHEDULE_EXCLUDED_SOURCES keeps a metered API out of automatic runs even
    when the stored schedule lists it."""

    def test_excluded_sources_never_reach_scrape_all(self):
        from backend import scheduler
        from backend.app import app
        from scrapers.job_scraper_manager import JobScraperManager

        seen = {}

        def capture(self_, sources=None, **kwargs):
            seen['sources'] = list(sources)
            raise RuntimeError('stop after capture')

        with mock.patch.object(Config, 'SCHEDULE_EXCLUDED_SOURCES', ['adzuna', 'jsearch']),                 mock.patch.object(scheduler, '_load_schedule',
                                  return_value={'sources': ['ats', 'adzuna', 'jsearch', 'foorilla']}),                 mock.patch.object(JobScraperManager, 'scrape_all', capture):
            result = scheduler.run_daily_search(app, trigger='scheduled')
        self.assertIn('error', result)
        self.assertEqual(seen['sources'], ['ats', 'foorilla'])


if __name__ == '__main__':
    unittest.main()
