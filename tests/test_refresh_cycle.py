"""The seven-hour refresh cycle: interval, startup, overlap, observability.

The production interval is seven hours and stays seven hours. Nothing here
shortens it — the schedule maths is pure, so a cycle is exercised by moving
``now`` rather than by waiting, and the last test asserts the shipped default
really is 7.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend import scheduler, scrape_state  # noqa: E402
from config.settings import Config  # noqa: E402
from services import refresh as refresh_service  # noqa: E402

NOW = datetime(2026, 9, 15, 12, 0, tzinfo=timezone.utc)


def _hours(n):
    return timedelta(hours=n)


class ProductionInterval(unittest.TestCase):
    def test_the_shipped_default_is_seven_hours(self):
        self.assertEqual(Config.SCHEDULE_INTERVAL_HOURS, 7.0)

    def test_the_shipped_default_mode_is_interval(self):
        self.assertEqual(Config.SCHEDULE_MODE, 'interval')

    def test_foorilla_is_in_the_scheduled_source_list(self):
        self.assertIn('foorilla', Config.DAILY_SOURCES)

    def test_foorilla_is_a_registered_source(self):
        self.assertIn('foorilla', Config.SOURCE_REGISTRY)


class IntervalMaths(unittest.TestCase):
    """Seven hours of elapsed time, simulated."""

    def test_first_run_is_one_interval_out_when_nothing_has_run(self):
        self.assertEqual(
            scheduler._compute_next_run(NOW, 7, last_run_at=None),
            NOW + _hours(7),
        )

    def test_the_cycle_anchors_on_the_last_completed_run(self):
        last = NOW - _hours(2)
        self.assertEqual(
            scheduler._compute_next_run(NOW, 7, last_run_at=last),
            last + _hours(7),
        )

    def test_a_run_older_than_one_interval_is_due_immediately(self):
        self.assertEqual(
            scheduler._compute_next_run(NOW, 7, last_run_at=NOW - _hours(9)),
            NOW,
        )

    def test_repeated_execution_keeps_a_seven_hour_spacing(self):
        fired, clock, last = [], NOW, None
        for _ in range(5):
            due = scheduler._compute_next_run(clock, 7, last_run_at=last)
            fired.append(due)
            last, clock = due, due
        gaps = [
            (b - a).total_seconds() / 3600.0 for a, b in zip(fired, fired[1:])
        ]
        self.assertEqual(gaps, [7.0, 7.0, 7.0, 7.0])

    def test_a_naive_last_run_is_read_as_utc(self):
        naive = (NOW - _hours(2)).replace(tzinfo=None)
        self.assertEqual(
            scheduler._compute_next_run(NOW, 7, last_run_at=naive),
            NOW + _hours(5),
        )

    def test_a_nonsense_interval_falls_back_to_the_configured_one(self):
        self.assertEqual(
            scheduler.resolve_interval_hours('not a number'),
            Config.SCHEDULE_INTERVAL_HOURS,
        )

    def test_a_zero_interval_is_clamped_off_the_busy_loop(self):
        self.assertGreaterEqual(
            scheduler.resolve_interval_hours(0),
            Config.SCHEDULE_MIN_INTERVAL_HOURS,
        )

    def test_a_deliberately_shorter_interval_is_still_honoured(self):
        self.assertEqual(scheduler.resolve_interval_hours(3), 3.0)


class StartupPass(unittest.TestCase):
    def test_a_database_that_has_never_refreshed_runs_immediately(self):
        self.assertTrue(scheduler._should_run_on_startup(NOW, None, 7))

    def test_a_recent_refresh_suppresses_the_startup_pass(self):
        self.assertFalse(
            scheduler._should_run_on_startup(NOW, NOW - _hours(1), 7)
        )

    def test_an_old_refresh_triggers_the_startup_pass(self):
        self.assertTrue(
            scheduler._should_run_on_startup(NOW, NOW - _hours(8), 7)
        )

    def test_exactly_one_grace_window_counts_as_due(self):
        self.assertTrue(
            scheduler._should_run_on_startup(NOW, NOW - _hours(7), 7)
        )

    def test_a_disabled_startup_pass_never_runs(self):
        self.assertFalse(scheduler._should_run_on_startup(NOW, None, 7,
                                                          enabled=False))

    def test_restarting_five_times_in_a_row_scrapes_once(self):
        """The grace window is what stops a dev-server loop re-scraping."""
        last = None
        runs = 0
        clock = NOW
        for _ in range(5):
            if scheduler._should_run_on_startup(clock, last, 7):
                runs += 1
                last = clock
            clock += timedelta(minutes=2)
        self.assertEqual(runs, 1)


class OverlapProtection(unittest.TestCase):
    def setUp(self):
        scrape_state._state.update({'status': 'idle', 'skipped_count': 0,
                                    'last_skipped_at': None})

    def tearDown(self):
        scrape_state._state.update({'status': 'idle', 'skipped_count': 0,
                                    'last_skipped_at': None})

    def test_only_one_refresh_can_hold_the_slot(self):
        scrape_state.begin(trigger='scheduled', sources=['foorilla'])
        with self.assertRaises(scrape_state.ScrapeInProgress):
            scrape_state.begin(trigger='manual', sources=['foorilla'])

    def test_a_skipped_tick_is_recorded_not_swallowed(self):
        scrape_state.begin(trigger='scheduled', sources=['foorilla'])
        try:
            scrape_state.begin(trigger='manual', sources=['foorilla'])
        except scrape_state.ScrapeInProgress:
            scrape_state.record_skip('manual', 'already running')
        snapshot = scrape_state.snapshot()
        self.assertEqual(snapshot['skipped_count'], 1)
        self.assertEqual(snapshot['last_skipped_trigger'], 'manual')
        self.assertIsNotNone(snapshot['last_skipped_at'])

    def test_recording_a_skip_does_not_disturb_the_running_scrape(self):
        scrape_state.begin(trigger='scheduled', sources=['foorilla'])
        scrape_state.record_skip('manual')
        self.assertEqual(scrape_state.snapshot()['status'], 'running')
        self.assertEqual(scrape_state.snapshot()['trigger'], 'scheduled')

    def test_the_slot_frees_up_after_a_run_finishes(self):
        scrape_state.begin(trigger='scheduled', sources=['foorilla'])
        scrape_state.finish({'total_new_jobs': 3})
        self.assertFalse(scrape_state.is_running())
        scrape_state.begin(trigger='manual', sources=['foorilla'])
        self.assertTrue(scrape_state.is_running())

    def test_a_failed_run_frees_the_slot_and_records_the_error(self):
        scrape_state.begin(trigger='scheduled', sources=['foorilla'])
        scrape_state.fail(RuntimeError('source unreachable'))
        snapshot = scrape_state.snapshot()
        self.assertFalse(scrape_state.is_running())
        self.assertEqual(snapshot['last_status'], 'failed')
        self.assertIn('source unreachable', snapshot['last_error'])


class SchedulerRestart(unittest.TestCase):
    def test_stop_clears_state_so_a_restart_is_clean(self):
        scheduler._active_schedule = {'enabled': True, 'interval_hours': 7}
        scheduler._fallback_next_run = NOW
        scheduler.stop()
        self.assertEqual(scheduler._active_schedule, {})
        self.assertIsNone(scheduler._fallback_next_run)
        self.assertIsNone(scheduler.next_run_time())

    def test_status_reports_the_resolved_cadence(self):
        scheduler._active_schedule = {
            'enabled': True, 'mode': 'interval', 'interval_hours': 7.0,
            'description': 'every 7 hours (America/New_York)',
        }
        try:
            status = scheduler.status()
            self.assertEqual(status['interval_hours'], 7.0)
            self.assertEqual(status['mode'], 'interval')
        finally:
            scheduler._active_schedule = {}


class RunStatusReporting(unittest.TestCase):
    """A run that never reported back must not read as 'still running'."""

    class _Run:
        def __init__(self, status, started_at):
            self.status = status
            self.started_at = started_at

    def setUp(self):
        scrape_state._state['status'] = 'idle'

    def test_a_completed_run_reports_completed(self):
        run = self._Run('completed', NOW - _hours(1))
        self.assertEqual(refresh_service.run_status(run, now=NOW), 'completed')

    def test_a_stale_running_row_reports_interrupted(self):
        run = self._Run('running', NOW - _hours(12))
        self.assertEqual(refresh_service.run_status(run, now=NOW), 'interrupted')

    def test_a_running_row_with_no_live_scrape_reports_interrupted(self):
        run = self._Run('running', NOW - timedelta(minutes=2))
        self.assertEqual(refresh_service.run_status(run, now=NOW), 'interrupted')

    def test_a_running_row_with_a_live_scrape_reports_running(self):
        scrape_state._state['status'] = 'running'
        try:
            run = self._Run('running', NOW - timedelta(minutes=2))
            self.assertEqual(refresh_service.run_status(run, now=NOW), 'running')
        finally:
            scrape_state._state['status'] = 'idle'


class HumanizedDurations(unittest.TestCase):
    def test_hours_and_minutes(self):
        self.assertEqual(refresh_service._humanize(2 * 3600 + 14 * 60), '2h 14m')

    def test_minutes_only(self):
        self.assertEqual(refresh_service._humanize(46 * 60), '46m')

    def test_days(self):
        self.assertEqual(refresh_service._humanize(30 * 3600), '1d 6h')

    def test_a_negative_age_is_clamped_rather_than_shown_as_the_future(self):
        self.assertEqual(refresh_service._humanize(-500), 'less than a minute')


if __name__ == '__main__':
    unittest.main()
