"""Canonical lifecycle status: ACTIVE / CLOSED / STALE / NEEDS_VERIFICATION.

Before ``services/lifecycle.py`` existed, "is this job still worth showing?"
was recombined from ``application_url_status``, ``verification_status`` and
``is_expired`` independently on every read path. These tests pin the single
definition, and in particular the two rules that are easy to get wrong:

* An unknown posting date must never be treated as old.
* An unchecked posting must never read as ACTIVE — absence of evidence is not
  evidence the job is live.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.settings import Config  # noqa: E402
from services.lifecycle import (  # noqa: E402
    ACTIVE, CLOSED, HIDDEN_BY_DEFAULT, NEEDS_VERIFICATION, STALE, STATUSES,
    evaluate, is_hidden_by_default, status_for,
)


def _ago(**kwargs):
    return datetime.now(timezone.utc) - timedelta(**kwargs)


def job(**kwargs):
    """A job dict with the fields lifecycle reads. Defaults to unchecked."""
    base = {
        'date_posted': _ago(days=2),
        'application_url_status': 'unknown',
        'last_verified_at': None,
    }
    base.update(kwargs)
    return base


class LifecycleStatusTests(unittest.TestCase):
    def test_verified_and_fresh_is_active(self):
        result = evaluate(job(
            application_url_status='verified',
            last_verified_at=_ago(hours=1),
        ))
        self.assertEqual(result['status'], ACTIVE)
        self.assertTrue(result['reason'])

    def test_dead_apply_url_is_closed(self):
        self.assertEqual(
            status_for(job(application_url_status='dead')), CLOSED,
        )

    def test_dead_url_outranks_freshness(self):
        """A posting from this morning whose link is dead is CLOSED, not new.

        Positive evidence the posting is gone is stronger than its age.
        """
        self.assertEqual(
            status_for(job(date_posted=_ago(hours=3),
                           application_url_status='dead')),
            CLOSED,
        )

    def test_past_age_policy_is_stale(self):
        old = _ago(days=Config.MAX_JOB_AGE_DAYS + 5)
        self.assertEqual(status_for(job(date_posted=old)), STALE)

    def test_verified_but_past_age_policy_is_still_stale(self):
        """Age outranks a good verification result."""
        self.assertEqual(
            status_for(job(
                date_posted=_ago(days=Config.MAX_JOB_AGE_DAYS + 1),
                application_url_status='verified',
                last_verified_at=_ago(minutes=5),
            )),
            STALE,
        )

    def test_just_inside_age_policy_is_not_stale(self):
        self.assertNotEqual(
            status_for(job(
                date_posted=_ago(days=Config.MAX_JOB_AGE_DAYS - 1),
                application_url_status='verified',
                last_verified_at=_ago(minutes=5),
            )),
            STALE,
        )

    def test_unknown_posting_date_is_never_stale(self):
        """An unknown date is not evidence of age — invariant 3.

        This is the rule that keeps the system from inventing a posting date in
        order to expire something.
        """
        for status in (evaluate(job(date_posted=None,
                                    application_url_status=url))['status']
                       for url in ('unknown', 'unverified', 'verified',
                                   'blocked', 'redirected')):
            self.assertNotEqual(status, STALE)

    def test_unchecked_url_needs_verification(self):
        for url_status in ('unknown', 'unverified', 'blocked', 'redirected'):
            with self.subTest(url_status=url_status):
                self.assertEqual(
                    status_for(job(application_url_status=url_status)),
                    NEEDS_VERIFICATION,
                    f'{url_status!r} is not evidence the job is live',
                )

    def test_missing_url_status_is_not_active(self):
        self.assertEqual(
            status_for(job(application_url_status=None)), NEEDS_VERIFICATION,
        )

    def test_stale_verification_needs_reverification(self):
        """A check that has aged out no longer counts as evidence."""
        self.assertEqual(
            status_for(job(
                application_url_status='verified',
                last_verified_at=_ago(hours=Config.VERIFY_STALE_AFTER_HOURS + 1),
            )),
            NEEDS_VERIFICATION,
        )

    def test_reason_is_always_populated(self):
        cases = [
            job(application_url_status='dead'),
            job(date_posted=_ago(days=Config.MAX_JOB_AGE_DAYS + 2)),
            job(application_url_status='unknown'),
            job(application_url_status='verified', last_verified_at=_ago(hours=1)),
        ]
        for case in cases:
            result = evaluate(case)
            self.assertIn(result['status'], STATUSES)
            self.assertTrue(result['reason'], 'every status must explain itself')
            self.assertTrue(result['label'])

    def test_works_on_objects_as_well_as_dicts(self):
        class Row:
            date_posted = _ago(days=1)
            application_url_status = 'verified'
            last_verified_at = _ago(hours=2)

        self.assertEqual(status_for(Row()), ACTIVE)

    def test_respects_explicit_max_age_override(self):
        posted = _ago(days=10)
        self.assertEqual(status_for(job(date_posted=posted), max_age_days=5), STALE)
        self.assertNotEqual(
            status_for(job(date_posted=posted), max_age_days=60), STALE,
        )


class RetentionTests(unittest.TestCase):
    """Which statuses drop out of the default views.

    The user's decision was to retain the records and hide them, never delete
    them, so that `first_seen` history keeps "newly discovered" honest.
    """

    def test_closed_and_stale_are_hidden_by_default(self):
        self.assertIn(CLOSED, HIDDEN_BY_DEFAULT)
        self.assertIn(STALE, HIDDEN_BY_DEFAULT)

    def test_active_and_needs_verification_are_shown(self):
        self.assertNotIn(ACTIVE, HIDDEN_BY_DEFAULT)
        self.assertNotIn(
            NEEDS_VERIFICATION, HIDDEN_BY_DEFAULT,
            'a job awaiting a check must still be reviewable, labelled as '
            'needing verification',
        )

    def test_is_hidden_by_default_matches_the_constant(self):
        for status in STATUSES:
            self.assertEqual(
                is_hidden_by_default(status), status in HIDDEN_BY_DEFAULT,
            )


if __name__ == '__main__':
    unittest.main()
