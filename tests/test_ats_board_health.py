"""Per-board health for the fan-out ATS source, and the Ashby date mapping.

Five of the sixteen originally configured ATS boards were dead 404s and
nothing detected it. A board that 404s returns zero jobs from inside a source
that reports ``success``, so it was indistinguishable from an employer with no
open roles — the Lever adapter in particular was running against a single dead
slug and had never been exercised on live data.

These tests pin the two guarantees that fixes that:

1. Every individual board fetch records its outcome, and failures are
   reportable while the run as a whole still succeeds.
2. Ashby's ``publishedAt`` maps to ``date_posted`` with origin ``feed``. That
   mapping is *correct* — Ashby genuinely keeps postings open for months — so
   the risk is silent drift, not a wrong value.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scrapers.ats_scraper import (  # noqa: E402
    AshbyScraper, AtsBoardScraper, GreenhouseScraper, LeverScraper,
)


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload if payload is not None else {}

    def json(self):
        return self._payload


class BoardDiagnosticsTests(unittest.TestCase):
    def test_dead_board_is_recorded_not_swallowed(self):
        scraper = GreenhouseScraper()
        scraper._reset_diagnostics()
        scraper.safe_get = lambda url, **kw: FakeResponse(404)

        jobs = scraper.fetch_board('gone-inc')

        self.assertEqual(jobs, [])
        self.assertEqual(len(scraper.board_diagnostics), 1)
        diag = scraper.board_diagnostics[0]
        self.assertFalse(diag['ok'])
        self.assertEqual(diag['http_status'], 404)
        self.assertEqual(diag['slug'], 'gone-inc')
        self.assertIn('404', diag['error'])

    def test_network_error_is_recorded(self):
        scraper = LeverScraper()
        scraper._reset_diagnostics()

        def boom(url, **kw):
            raise OSError('connection reset')

        scraper.safe_get = boom
        self.assertEqual(scraper.fetch_board('flaky'), [])
        diag = scraper.board_diagnostics[0]
        self.assertFalse(diag['ok'])
        self.assertIn('connection reset', diag['error'])

    def test_successful_board_is_recorded_with_a_count(self):
        scraper = GreenhouseScraper()
        scraper._reset_diagnostics()
        scraper.safe_get = lambda url, **kw: FakeResponse(200, {'jobs': [
            {'id': 1, 'title': 'Data Engineer', 'absolute_url': 'https://x/1',
             'location': {'name': 'Boston, MA'}, 'content': 'SQL and ETL work'},
        ]})

        jobs = scraper.fetch_board('live-co')

        self.assertEqual(len(jobs), 1)
        diag = scraper.board_diagnostics[0]
        self.assertTrue(diag['ok'])
        self.assertEqual(diag['http_status'], 200)
        self.assertEqual(diag['jobs'], 1)

    def test_reachable_board_with_no_postings_is_ok_but_empty(self):
        """HTTP 200 with zero jobs is a real answer, not a failure."""
        scraper = GreenhouseScraper()
        scraper._reset_diagnostics()
        scraper.safe_get = lambda url, **kw: FakeResponse(200, {'jobs': []})

        scraper.fetch_board('hiring-freeze')

        diag = scraper.board_diagnostics[0]
        self.assertTrue(diag['ok'], 'a reachable board has not failed')
        self.assertEqual(diag['jobs'], 0)


class FanOutHealthTests(unittest.TestCase):
    def _scraper_with(self, diagnostics):
        scraper = AtsBoardScraper()
        scraper.board_diagnostics = diagnostics
        return scraper

    def test_health_summary_counts_each_outcome(self):
        scraper = self._scraper_with([
            {'platform': 'greenhouse', 'slug': 'a', 'ok': True, 'jobs': 12,
             'http_status': 200, 'error': None},
            {'platform': 'greenhouse', 'slug': 'b', 'ok': True, 'jobs': 0,
             'http_status': 200, 'error': None},
            {'platform': 'lever', 'slug': 'c', 'ok': False, 'jobs': 0,
             'http_status': 404, 'error': 'HTTP 404'},
        ])

        summary = scraper.health_summary()

        self.assertEqual(summary['boards_total'], 3)
        self.assertEqual(summary['boards_ok'], 2)
        self.assertEqual(summary['boards_failed'], 1)
        self.assertEqual(summary['boards_empty'], 1)
        self.assertEqual(summary['failures'][0]['slug'], 'c')

    def test_failure_message_names_the_broken_boards(self):
        scraper = self._scraper_with([
            {'platform': 'greenhouse', 'slug': 'ok-co', 'ok': True, 'jobs': 5,
             'http_status': 200, 'error': None},
            {'platform': 'lever', 'slug': 'dead-co', 'ok': False, 'jobs': 0,
             'http_status': 404, 'error': 'HTTP 404'},
        ])

        message = scraper.failure_message()

        self.assertIsNotNone(message)
        self.assertIn('dead-co', message)
        self.assertIn('404', message)
        self.assertNotIn('ok-co', message)

    def test_no_message_when_every_board_is_reachable(self):
        scraper = self._scraper_with([
            {'platform': 'greenhouse', 'slug': 'a', 'ok': True, 'jobs': 3,
             'http_status': 200, 'error': None},
        ])
        self.assertIsNone(scraper.failure_message())

    def test_empty_boards_alone_do_not_produce_a_failure_message(self):
        scraper = self._scraper_with([
            {'platform': 'greenhouse', 'slug': 'quiet', 'ok': True, 'jobs': 0,
             'http_status': 200, 'error': None},
        ])
        self.assertIsNone(scraper.failure_message())


class AshbyDateMappingTests(unittest.TestCase):
    """``publishedAt`` -> ``date_posted``, origin ``feed``.

    Verified against the live Ramp board: Ashby returns a genuine ISO
    timestamp, and postings are routinely months old. The date is right; the
    age gate in ``_filter_and_score`` is what decides whether to keep it.
    """

    def _fetch(self, item):
        scraper = AshbyScraper()
        scraper._reset_diagnostics()
        scraper.safe_get = lambda url, **kw: FakeResponse(200, {'jobs': [item]})
        return scraper.fetch_board('some-co')

    def test_published_at_becomes_date_posted_from_the_feed(self):
        jobs = self._fetch({
            'id': 'abc', 'title': 'Data Engineer',
            'publishedAt': '2026-04-07T17:12:35.753+00:00',
            'jobUrl': 'https://jobs.ashbyhq.com/some-co/abc',
            'applyUrl': 'https://jobs.ashbyhq.com/some-co/abc/application',
            'location': 'New York, NY', 'descriptionPlain': 'SQL, ETL, python',
        })

        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job['date_posted_origin'], 'feed')
        self.assertIsNotNone(job['date_posted'])
        self.assertEqual(job['date_posted'].year, 2026)
        self.assertEqual(job['date_posted'].month, 4)
        self.assertEqual(job['date_posted'].day, 7)

    def test_months_old_posting_keeps_its_real_date(self):
        """Ashby's old dates are real. They must not be nudged toward now."""
        jobs = self._fetch({
            'id': 'old', 'title': 'Data Engineer',
            'publishedAt': '2026-01-12T16:46:17.571+00:00',
            'jobUrl': 'https://jobs.ashbyhq.com/some-co/old',
            'location': 'Remote', 'descriptionPlain': 'SQL and data pipelines',
        })
        self.assertEqual(jobs[0]['date_posted'].month, 1)

    def test_missing_published_at_yields_unknown_not_a_guess(self):
        jobs = self._fetch({
            'id': 'nodate', 'title': 'Data Engineer',
            'jobUrl': 'https://jobs.ashbyhq.com/some-co/nodate',
            'location': 'Remote', 'descriptionPlain': 'SQL and data pipelines',
        })
        self.assertIsNone(jobs[0]['date_posted'])
        self.assertEqual(jobs[0]['date_posted_origin'], 'unknown')

    def test_unparseable_published_at_yields_unknown(self):
        jobs = self._fetch({
            'id': 'bad', 'title': 'Data Engineer',
            'publishedAt': 'last Tuesday',
            'jobUrl': 'https://jobs.ashbyhq.com/some-co/bad',
            'location': 'Remote', 'descriptionPlain': 'SQL and data pipelines',
        })
        self.assertIsNone(jobs[0]['date_posted'])
        self.assertEqual(jobs[0]['date_posted_origin'], 'unknown')


class ConfiguredBoardsTests(unittest.TestCase):
    def test_no_board_uses_a_slug_verified_dead(self):
        """The five slugs verified as 404 on 2026-09-10 must stay removed.

        No replacement was invented for them; the employers have left public
        Greenhouse/Lever.
        """
        from config.settings import Config

        dead = {
            ('greenhouse', 'shopify'), ('lever', 'netflix'),
            ('greenhouse', 'fidelity'), ('greenhouse', 'wayfair'),
            ('greenhouse', 'chewy'),
        }
        configured = {
            ((b.get('platform') or '').lower(), b.get('slug'))
            for b in getattr(Config, 'ATS_BOARDS', [])
        }
        self.assertEqual(configured & dead, set())

    def test_every_board_has_a_supported_platform_and_slug(self):
        from config.settings import Config
        from scripts.verify_ats_boards import ENDPOINTS

        for board in getattr(Config, 'ATS_BOARDS', []):
            with self.subTest(board=board.get('slug')):
                self.assertIn((board.get('platform') or '').lower(), ENDPOINTS)
                self.assertTrue(board.get('slug'))
                self.assertTrue(board.get('company'))

    def test_lever_adapter_has_at_least_one_configured_board(self):
        """Regression: Lever's only board was a dead slug for an unknown time,
        leaving the adapter with no live coverage at all."""
        from config.settings import Config

        lever = [b for b in getattr(Config, 'ATS_BOARDS', [])
                 if (b.get('platform') or '').lower() == 'lever']
        self.assertTrue(lever, 'the Lever adapter needs at least one board')


if __name__ == '__main__':
    unittest.main()
