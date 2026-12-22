"""Persistent quotas for metered APIs (services/api_quota.py).

Every test runs against the isolated test database with fake providers or
mocked sessions; nothing here reaches the network (conftest blocks it).
"""

import os
import sys
import threading
import unittest
from datetime import datetime, timedelta, timezone, date
from unittest import mock

import requests
from sqlalchemy import create_engine, text

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app import app  # noqa: E402
from backend.models import db  # noqa: E402
from config.settings import Config  # noqa: E402
from services import api_quota  # noqa: E402
from services.api_quota import QuotaExhausted, QuotaGate  # noqa: E402

NOW = datetime(2026, 12, 14, 18, 0, tzinfo=timezone.utc)


def _quota(**overrides):
    cfg = {'required': ('total',), 'total': None, 'daily': None, 'cycle': None,
           'reset_day': None, 'used_before': 0, 'manual_run_calls': 1}
    cfg.update(overrides)
    return cfg


class QuotaTestCase(unittest.TestCase):
    provider = None

    def setUp(self):
        self.ctx = app.app_context()
        self.ctx.push()
        self.addCleanup(self.ctx.pop)
        self.engine = db.engine
        self.provider = f'test_{self.id().rsplit(".", 1)[-1]}'[:40]
        with self.engine.begin() as conn:
            conn.execute(text('DELETE FROM api_quota_usage WHERE provider = :p'),
                         {'p': self.provider})
            conn.execute(text('DELETE FROM api_quota_state WHERE provider = :p'),
                         {'p': self.provider})

    def configure(self, **cfg):
        quotas = dict(Config.API_QUOTAS)
        quotas[self.provider] = _quota(**cfg)
        patcher = mock.patch.object(Config, 'API_QUOTAS', quotas)
        patcher.start()
        self.addCleanup(patcher.stop)
        return QuotaGate(self.provider, self.engine)


class LimitTests(QuotaTestCase):
    def test_unconfigured_sends_nothing_and_counts_nothing(self):
        gate = self.configure(required=('daily', 'cycle', 'reset_day'))
        with self.assertRaises(QuotaExhausted) as raised:
            gate.take(now=NOW)
        self.assertIn('Quota not configured', str(raised.exception))
        info = api_quota.status(self.provider, now=NOW)
        self.assertEqual(info['state'], api_quota.STATE_NOT_CONFIGURED)
        self.assertEqual(info['used_total'], 0)

    def test_trial_allowance_with_known_prior_use(self):
        gate = self.configure(total=3, used_before=1)
        self.assertEqual(api_quota.status(self.provider, now=NOW)['used_total'], 1)
        gate.take(now=NOW)
        gate.take(now=NOW)
        with self.assertRaises(QuotaExhausted) as raised:
            gate.take(now=NOW)
        self.assertIn('does not renew', str(raised.exception))
        # A trial does not come back the next day or the next month.
        with self.assertRaises(QuotaExhausted):
            gate.take(now=NOW + timedelta(days=40))

    def test_seed_applies_once_and_only_raises(self):
        self.configure(total=10, used_before=2)
        api_quota.status(self.provider, now=NOW)
        api_quota.status(self.provider, now=NOW)
        self.assertEqual(api_quota.status(self.provider, now=NOW)['used_total'], 2)
        self.configure(total=10, used_before=3)
        self.assertEqual(api_quota.status(self.provider, now=NOW)['used_total'], 3)
        self.configure(total=10, used_before=0)
        self.assertEqual(api_quota.status(self.provider, now=NOW)['used_total'], 3)

    def test_usage_survives_a_restart(self):
        gate = self.configure(total=2)
        gate.take(now=NOW)
        fresh_engine = create_engine(str(self.engine.url))
        try:
            with self.assertRaises(QuotaExhausted):
                QuotaGate(self.provider, fresh_engine).take(now=NOW)
                QuotaGate(self.provider, fresh_engine).take(now=NOW)
        finally:
            fresh_engine.dispose()
        self.assertEqual(api_quota.status(self.provider, now=NOW)['used_total'], 2)

    def test_daily_limit_resets_at_utc_midnight(self):
        gate = self.configure(required=('daily',), daily=2)
        gate.take(now=NOW)
        gate.take(now=NOW)
        with self.assertRaises(QuotaExhausted) as raised:
            gate.take(now=NOW)
        self.assertIn('resets 00:00 UTC', str(raised.exception))
        gate.take(now=NOW + timedelta(hours=7))  # 01:00 UTC next day

    def test_billing_cycle_limit_and_reset_day(self):
        gate = self.configure(required=('daily', 'cycle', 'reset_day'),
                              daily=10, cycle=3, reset_day=20)
        for days in (0, 1, 2):
            gate.take(now=NOW + timedelta(days=days))
        with self.assertRaises(QuotaExhausted) as raised:
            gate.take(now=NOW + timedelta(days=3))  # Dec 17, cycle began Nov 20
        self.assertIn('resets 2026-12-20', str(raised.exception))
        gate.take(now=NOW + timedelta(days=6))  # Dec 20: new cycle

    def test_cycle_dates_clamp_to_short_months(self):
        self.assertEqual(api_quota.cycle_start(date(2027, 2, 28), 31), date(2027, 2, 28))
        self.assertEqual(api_quota.cycle_start(date(2027, 2, 27), 31), date(2027, 1, 31))
        self.assertEqual(api_quota.next_cycle_start(date(2027, 1, 31), 31), date(2027, 2, 28))

    def test_concurrent_runs_never_exceed_the_limit(self):
        self.configure(total=5)
        engines = [create_engine(str(self.engine.url), connect_args={'timeout': 30})
                   for _ in range(4)]
        granted, refused = [], []

        def worker(engine):
            gate = QuotaGate(self.provider, engine)
            for _ in range(4):
                try:
                    gate.take(now=NOW)
                    granted.append(1)
                except QuotaExhausted:
                    refused.append(1)

        threads = [threading.Thread(target=worker, args=(e,)) for e in engines]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for e in engines:
            e.dispose()
        self.assertEqual(len(granted), 5)
        self.assertEqual(len(refused), 11)
        self.assertEqual(api_quota.status(self.provider, now=NOW)['used_total'], 5)

    def test_429_pauses_until_the_next_utc_day(self):
        gate = self.configure(total=100)
        gate.block_until_reset('Provider returned HTTP 429', now=NOW)
        with self.assertRaises(QuotaExhausted) as raised:
            gate.take(now=NOW)
        self.assertIn('HTTP 429', str(raised.exception))
        gate.take(now=NOW + timedelta(hours=7))

    def test_rotation_wraps(self):
        self.assertEqual(api_quota.rotated('abcd', 5), list('bcda'))
        self.assertEqual(api_quota.rotated([], 3), [])


def _resp(status, payload=None):
    resp = mock.Mock(status_code=status)
    resp.json.return_value = payload if payload is not None else {}
    return resp


class AdapterEnforcementTests(QuotaTestCase):
    """The adapters count at the transport, so every attempt is charged."""

    def _adzuna(self, total=25, cap=5):
        from scrapers.adzuna_scraper import AdzunaScraper
        quotas = dict(Config.API_QUOTAS)
        quotas['adzuna'] = _quota(total=total)
        for patcher in (mock.patch.object(Config, 'API_QUOTAS', quotas),
                        mock.patch.multiple(Config, ADZUNA_APP_ID='id', ADZUNA_APP_KEY='key'),
                        mock.patch('scrapers.adzuna_scraper.time.sleep')):
            patcher.start()
            self.addCleanup(patcher.stop)
        with self.engine.begin() as conn:
            conn.execute(text("DELETE FROM api_quota_usage WHERE provider = 'adzuna'"))
            conn.execute(text("DELETE FROM api_quota_state WHERE provider = 'adzuna'"))
        scraper = AdzunaScraper()
        scraper.quota = QuotaGate('adzuna', self.engine)
        scraper.max_calls = cap
        return scraper

    def used(self, provider='adzuna'):
        return api_quota.status(provider)['used_total']

    def test_failed_requests_are_counted(self):
        scraper = self._adzuna()
        with mock.patch.object(scraper.session, 'get',
                               side_effect=requests.ConnectionError('down')) as get:
            scraper.scrape()
        self.assertEqual(get.call_count, 5)
        self.assertEqual(self.used(), 5)

    def test_ssl_retry_is_a_second_call(self):
        scraper = self._adzuna(cap=1)
        responses = [requests.exceptions.SSLError('handshake'), _resp(200, {'results': []})]
        with mock.patch.object(scraper.session, 'get', side_effect=responses):
            scraper.scrape()
        self.assertEqual(self.used(), 2)

    def test_auth_error_stops_the_run(self):
        scraper = self._adzuna(cap=5)
        with mock.patch.object(scraper.session, 'get', return_value=_resp(401)) as get:
            scraper.scrape()
        self.assertEqual(get.call_count, 1)
        self.assertIn('HTTP 401', scraper.failure_message())

    def test_429_stops_and_pauses(self):
        scraper = self._adzuna(cap=5)
        with mock.patch.object(scraper.session, 'get', return_value=_resp(429)) as get:
            scraper.scrape()
        self.assertEqual(get.call_count, 1)
        self.assertEqual(api_quota.status('adzuna')['state'], api_quota.STATE_REACHED)

    def test_exhausted_allowance_sends_nothing(self):
        scraper = self._adzuna(total=2, cap=5)
        with mock.patch.object(scraper.session, 'get',
                               return_value=_resp(200, {'results': []})) as get:
            scraper.scrape()
        self.assertEqual(get.call_count, 2)
        self.assertIn('Quota reached', scraper.failure_message() or scraper.stopped)

    def test_no_gate_means_no_request(self):
        scraper = self._adzuna()
        scraper.quota = None
        with mock.patch.object(scraper.session, 'get') as get:
            scraper.scrape()
        get.assert_not_called()
        self.assertIn('Quota store unavailable', scraper.failure_message())

    def test_rotation_moves_on_between_runs(self):
        scraper = self._adzuna(cap=1)
        sent = []

        def record(url, **kwargs):
            sent.append((kwargs['params']['what'], kwargs['params'].get('where')))
            return _resp(200, {'results': []})

        for _ in range(3):
            with mock.patch.object(scraper.session, 'get', side_effect=record):
                scraper.scrape()
        self.assertEqual(len(set(sent)), 3)
        self.assertEqual(len({w for w, _ in sent}), 3)

    def test_jsearch_rotates_queries(self):
        from scrapers.jsearch_scraper import JSearchScraper
        quotas = dict(Config.API_QUOTAS)
        quotas['jsearch'] = _quota(required=('daily',), daily=50)
        for patcher in (mock.patch.object(Config, 'API_QUOTAS', quotas),
                        mock.patch.object(Config, 'JSEARCH_API_KEY', 'k'),
                        mock.patch('scrapers.jsearch_scraper.time.sleep')):
            patcher.start()
            self.addCleanup(patcher.stop)
        with self.engine.begin() as conn:
            conn.execute(text("DELETE FROM api_quota_usage WHERE provider = 'jsearch'"))
            conn.execute(text("DELETE FROM api_quota_state WHERE provider = 'jsearch'"))
        scraper = JSearchScraper()
        scraper.quota = QuotaGate('jsearch', self.engine)
        scraper.max_calls = 2
        queries = []

        def record(url, **kwargs):
            queries.append(kwargs['params']['query'])
            return _resp(200, {'data': {'jobs': []}})

        for _ in range(4):
            with mock.patch.object(scraper.session, 'get', side_effect=record):
                scraper.scrape()
        self.assertEqual(queries, list(Config.JSEARCH_QUERIES))


class ManagerTests(QuotaTestCase):
    def test_manual_runs_are_capped_scheduled_are_not(self):
        from scrapers.job_scraper_manager import JobScraperManager
        manager = JobScraperManager(db.session)
        manager._apply_run_caps('manual')
        self.assertEqual(manager.scrapers['adzuna'].max_calls,
                         Config.API_QUOTAS['adzuna']['manual_run_calls'])
        manager = JobScraperManager(db.session)
        manager._apply_run_caps('scheduled')
        self.assertEqual(manager.scrapers['adzuna'].max_calls, Config.MAX_ADZUNA_CALLS)

    def test_gates_are_attached(self):
        from scrapers.job_scraper_manager import JobScraperManager
        manager = JobScraperManager(db.session)
        self.assertIsNotNone(manager.scrapers['adzuna'].quota)
        self.assertIsNotNone(manager.scrapers['jsearch'].quota)
        self.assertIsNone(manager.scrapers['remoteok'].quota)

    def test_off_target_titles_from_search_apis_are_rejected(self):
        """The titles Adzuna's one live call stored on 2026-12-14."""
        from scrapers.job_scraper_manager import JobScraperManager
        manager = JobScraperManager(db.session)
        titles = {
            'Analytics Engineer - dbt/SQL/Python - Boston, Ma': True,
            'AI Solutions Specialist': True,
            'Configuration Management Specialist': False,
            'Biology/Public Health Surveillance SI Specialist': False,
            'Enterprise Sales System Engineer': False,
            'Manufacturing Digital Apps Developer': False,
            'Graduate Recruitment Opportunities (GRO) - Technology': False,
            'Managing Consultant - Impact Evaluation': False,
            'Industrial Edge / IIoT Engineer': False,
        }
        jobs = [{'title': t, 'company': 'X', 'location': 'Boston, MA', 'source': 'adzuna',
                 'description': '', 'job_url': f'https://example.com/{i}'}
                for i, t in enumerate(titles)]
        accepted = {j['title'] for j in manager._filter_and_score(jobs, 0)}
        self.assertEqual(manager._last_rejections['off_target_title'], 7)
        self.assertEqual(accepted, {t for t, keep in titles.items() if keep})

    def test_board_sources_are_not_title_gated_here(self):
        from scrapers.job_scraper_manager import JobScraperManager
        manager = JobScraperManager(db.session)
        manager._filter_and_score([{'title': 'Enterprise Sales System Engineer',
                                    'company': 'X', 'location': 'Boston, MA',
                                    'source': 'remoteok', 'description': '',
                                    'job_url': 'https://example.com/r'}], 0)
        self.assertEqual(manager._last_rejections['off_target_title'], 0)


class SourcesPageTests(QuotaTestCase):
    def _health(self, quotas):
        with mock.patch.object(Config, 'API_QUOTAS', quotas), \
                mock.patch.multiple(Config, ADZUNA_APP_ID='id', ADZUNA_APP_KEY='key',
                                    JSEARCH_API_KEY='k', ENABLE_ADZUNA=True,
                                    ENABLE_JSEARCH=True):
            rows = app.test_client().get('/api/sources/metrics').get_json()
        rows = rows if isinstance(rows, list) else rows['sources']
        return {r['source']: r for r in rows}

    def test_quota_states_read_apart_from_disabled_and_failing(self):
        with self.engine.begin() as conn:
            for p in ('adzuna', 'jsearch'):
                conn.execute(text('DELETE FROM api_quota_usage WHERE provider = :p'), {'p': p})
                conn.execute(text('DELETE FROM api_quota_state WHERE provider = :p'), {'p': p})
        quotas = {'adzuna': _quota(total=1, used_before=1),
                  'jsearch': _quota(required=('daily', 'cycle', 'reset_day'))}
        by = self._health(quotas)
        self.assertEqual(by['adzuna']['health'], 'Quota reached')
        self.assertIn('does not renew', by['adzuna']['disabled_reason'])
        self.assertEqual(by['jsearch']['health'], 'Quota not configured')
        self.assertIn('JSEARCH_QUOTA_DAILY', by['jsearch']['disabled_reason'])
        self.assertEqual(by['adzuna']['health_state'], 'quota')

        quotas['adzuna'] = _quota(total=25, used_before=1)
        with self.engine.begin() as conn:
            conn.execute(text("DELETE FROM api_quota_usage WHERE provider = 'adzuna'"))
            conn.execute(text("DELETE FROM api_quota_state WHERE provider = 'adzuna'"))
        by = self._health(quotas)
        self.assertTrue(by['adzuna']['configured'])
        self.assertIn('1 of 25 trial calls used', by['adzuna']['quota_summary'])


if __name__ == '__main__':
    unittest.main()
