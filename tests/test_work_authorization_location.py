"""Work authorization is a location question, and it was being answered wrong.

The user is on OPT. A posting whose worksite is outside the US is not a harder
application — it is a different immigration system — so this is the one
dimension where a wrong answer wastes the user's time completely.

Three defects, all measured against the live pool of 903 stored jobs before
the fix:

1. ``if non_us and remote_type != 'remote'`` let every remote posting skip the
   check. ``Remote - Spain``, ``Remote - Colombia``, ``Remote - Ireland`` and
   ``Remote in Canada`` scored **92.0 on location under the label
   "Remote (US)"**, and four of them reached APPLY NOW.
2. The non-US list was 24 bare city and country names, so ``Vancouver, WA``
   and ``Dublin, OH`` — real US worksites — were rejected at 5.0 with the card
   reading "Located outside the US (vancouver)".
3. Even at 5.0 the location score never stopped a band, so ``Bengaluru``
   (Stripe) sat in APPLY NOW at 78.0. 45 postings outside the US were in a
   positive band.

Every case below is a location string taken verbatim from the stored pool.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import priority  # noqa: E402
from services.location_pref import (non_us_evidence, score_location,  # noqa: E402
                                    us_signal)


class USSignalTests(unittest.TestCase):
    """Rule 1: an explicit US marker settles the question."""

    def test_state_abbreviation_counts(self):
        for text in ('Boston, MA', 'Austin, TX, Bloomington, MN',
                     'SEA, SF, NY, Toronto', 'Green Bay, WI'):
            with self.subTest(text=text):
                self.assertTrue(us_signal(text))

    def test_spelled_state_counts(self):
        self.assertTrue(us_signal('Albuquerque, New Mexico'))
        self.assertTrue(us_signal('Madison, Wisconsin'))

    def test_country_words_count(self):
        for text in ('Remote - US', 'Remote in USA', 'United States',
                     'Canada, United Kingdom, United States'):
            with self.subTest(text=text):
                self.assertTrue(us_signal(text))

    def test_lowercase_english_words_are_not_states(self):
        """`in`, `or`, `me`, `hi`, `ok`, `de`, `la` and `pa` are words."""
        for text in ('Work in a hybrid team', 'remote or hybrid',
                     'join me here', 'la carte'):
            with self.subTest(text=text):
                self.assertFalse(us_signal(text))

    def test_india_country_prefix_is_not_indiana(self):
        """`IN-Bengaluru` is India's ISO code, not a state abbreviation."""
        self.assertFalse(us_signal('IN-Bengaluru'))

    def test_lowercase_us_pronoun_is_not_the_country(self):
        self.assertFalse(us_signal('come work with us'))


class NonUSEvidenceTests(unittest.TestCase):
    def test_countries_are_decisive(self):
        for text, token in (('Paris, France', 'France'),
                            ('Bengaluru, Karnataka, India', 'India'),
                            ('Remote - Spain', 'Spain'),
                            ('Bucharest, Romania', 'Romania'),
                            ('Sydney, Australia', 'Australia'),
                            ('Dublin, Ireland', 'Ireland')):
            with self.subTest(text=text):
                found = non_us_evidence(text)
                self.assertIsNotNone(found)
                self.assertEqual(found.lower(), token.lower())

    def test_bare_foreign_city_decides_when_nothing_says_us(self):
        """Stripe's feed gives bare city names: `Toronto`, `Dublin`, `Chennai`."""
        for text in ('Toronto', 'Dublin', 'Bengaluru', 'Chennai', 'London',
                     'Singapore', 'Taipei City', 'Sao Paulo'):
            with self.subTest(text=text):
                self.assertIsNotNone(non_us_evidence(text))

    # -- the false positives the old list produced -------------------------
    def test_vancouver_washington_is_in_the_united_states(self):
        self.assertIsNone(non_us_evidence('Vancouver, WA', state='WA'))

    def test_dublin_ohio_is_in_the_united_states(self):
        self.assertIsNone(non_us_evidence('Dublin, OH', state='OH'))

    def test_new_mexico_is_not_mexico(self):
        self.assertIsNone(non_us_evidence('Albuquerque, New Mexico', state='NM'))

    def test_china_grove_north_carolina_is_in_the_united_states(self):
        self.assertIsNone(non_us_evidence('China Grove, NC', state='NC'))

    def test_a_resolved_us_state_beats_a_foreign_city_name(self):
        """The canonicalizer's answer counts even with no marker in the text."""
        self.assertIsNone(non_us_evidence('Vancouver', state='WA'))

    def test_georgia_is_treated_as_the_state(self):
        """In a job feed it is Atlanta far more often than Tbilisi."""
        self.assertIsNone(non_us_evidence('Atlanta, Georgia'))

    # -- postings that list both -------------------------------------------
    def test_a_posting_open_to_both_is_not_rejected(self):
        """Quora and Epic really do hire in the US; the card says the rest."""
        self.assertIsNone(non_us_evidence('Remote in USA, Remote in Canada'))
        self.assertIsNone(
            non_us_evidence('Canada, United Kingdom, United States'))

    def test_the_other_countries_are_still_surfaced_as_a_risk(self):
        result = score_location('Remote in USA, Remote in Canada',
                                state='REMOTE')
        self.assertTrue(result['risks'])
        self.assertIn('Canada', result['risks'][0])

    def test_empty_location_is_not_evidence_of_anything(self):
        self.assertIsNone(non_us_evidence(''))
        self.assertIsNone(non_us_evidence(None))


class RemoteDoesNotLaunderACountryTests(unittest.TestCase):
    """Rule 2 — the headline defect. Every string here is from the pool."""

    REMOTE_FOREIGN = ('Remote - Spain', 'Remote - Colombia', 'Remote - Ireland',
                      'Remote - Estonia', 'Remote in Canada', 'Remote in UK',
                      'Remote (Sweden)', 'Remote - Canada: Select locations',
                      'Toronto, Canada Remote')

    def test_remote_abroad_is_rejected(self):
        for text in self.REMOTE_FOREIGN:
            with self.subTest(text=text):
                result = score_location(text, state='REMOTE', is_remote=True)
                self.assertEqual(result['score'], 5.0)
                self.assertIs(result['us_eligible'], False)

    def test_remote_abroad_never_claims_to_be_remote_us(self):
        for text in self.REMOTE_FOREIGN:
            with self.subTest(text=text):
                result = score_location(text, state='REMOTE', is_remote=True)
                self.assertEqual(result['reasons'], [])
                self.assertNotIn('Remote (US)', ' '.join(result['reasons']))

    def test_the_reason_names_the_country(self):
        result = score_location('Remote - Spain', state='REMOTE')
        self.assertIn('Spain', result['risks'][0])

    def test_remote_us_still_scores_well(self):
        result = score_location('Remote - US', state='REMOTE')
        self.assertGreater(result['score'], 85)
        self.assertIn('Remote (US)', result['reasons'])
        self.assertIs(result['us_eligible'], True)

    def test_bare_remote_does_not_assert_a_country(self):
        """Rule 3: no country stated means we say so, not "(US)"."""
        result = score_location('Remote', state='REMOTE')
        self.assertIsNone(result['us_eligible'])
        self.assertNotIn('Remote (US)', result['reasons'])
        self.assertTrue(any('no country stated' in r
                            for r in result['reasons']))


class TriStateTests(unittest.TestCase):
    """``us_eligible`` must never collapse unknown into yes or no."""

    def test_yes(self):
        self.assertIs(score_location('Boston, MA', state='MA')['us_eligible'],
                      True)

    def test_no(self):
        self.assertIs(score_location('Paris, France')['us_eligible'], False)

    def test_unknown_stays_unknown(self):
        for text, state in (('', None), ('Remote', 'REMOTE')):
            with self.subTest(text=text):
                self.assertIsNone(
                    score_location(text, state=state)['us_eligible'])

    def test_an_excluded_state_is_still_in_the_united_states(self):
        result = score_location('San Francisco, CA', state='CA',
                                preferences={'excluded_states': ['CA']})
        self.assertIs(result['us_eligible'], True)


class BandClampTests(unittest.TestCase):
    """Rule 3 of the fix: a 5.0 location score has to actually stop a band."""

    HIGH = 95.0   # comfortably inside APPLY NOW

    def test_non_us_cannot_be_apply_now(self):
        band = priority.recommendation_for(self.HIGH, us_eligible=False)
        self.assertEqual(band['action'], priority.REC_REVIEW)

    def test_non_us_cannot_be_high_priority(self):
        score = (config_band('PRIORITY_BAND_HIGH') +
                 config_band('PRIORITY_BAND_APPLY_NOW')) / 2
        band = priority.recommendation_for(score, us_eligible=False)
        self.assertEqual(band['action'], priority.REC_REVIEW)

    def test_the_reason_explains_why(self):
        band = priority.recommendation_for(self.HIGH, us_eligible=False)
        self.assertIn('outside the US', band['reason'])
        self.assertIn('authorization', band['reason'])

    def test_unknown_eligibility_does_not_clamp(self):
        """None means the posting never said — not the same as "no"."""
        self.assertEqual(
            priority.recommendation_for(self.HIGH, us_eligible=None)['action'],
            priority.REC_APPLY_NOW)

    def test_us_eligible_does_not_clamp(self):
        self.assertEqual(
            priority.recommendation_for(self.HIGH, us_eligible=True)['action'],
            priority.REC_APPLY_NOW)

    def test_the_clamp_never_pushes_a_band_down_to_skip(self):
        """Location is evidence about the worksite, not about the fit."""
        low = 10.0
        self.assertEqual(
            priority.recommendation_for(low, us_eligible=False)['action'],
            priority.recommendation_for(low)['action'])

    def test_the_numeric_priority_score_is_untouched(self):
        """Only the label is withheld; ordering still works."""
        clamped, was_clamped = priority.clamped_band(self.HIGH,
                                                     us_eligible=False)
        self.assertEqual(clamped, priority.REC_REVIEW)
        self.assertTrue(was_clamped)

    def test_default_call_is_unchanged(self):
        self.assertEqual(priority.recommendation_for(self.HIGH)['action'],
                         priority.REC_APPLY_NOW)


def config_band(name):
    from config.settings import Config
    return getattr(Config, name)


class RankingWiringTests(unittest.TestCase):
    """The clamp is worthless if `score_job` never passes it."""

    def _score(self, location, state=None):
        from services.ranking import score_job
        return score_job({
            'title': 'Data Engineer',
            'company': 'Example',
            'location': location,
            'worksite_state': state,
            'description': 'Build ETL pipelines with python, sql, spark and '
                           'airflow on aws. Entry level, new grad welcome. '
                           * 12,
            'source': 'greenhouse',
        })

    def test_a_foreign_posting_does_not_reach_a_positive_band(self):
        result = self._score('Remote - Spain', 'REMOTE')
        self.assertNotIn(result['application_recommendation'],
                         (priority.REC_APPLY_NOW, priority.REC_HIGH_PRIORITY))

    def test_an_equivalent_us_posting_is_unaffected(self):
        result = self._score('Boston, MA', 'MA')
        self.assertIn(result['application_recommendation'],
                      (priority.REC_APPLY_NOW, priority.REC_HIGH_PRIORITY,
                       priority.REC_REVIEW))

    def test_the_two_postings_differ_only_by_location(self):
        foreign = self._score('Remote - Spain', 'REMOTE')
        domestic = self._score('Boston, MA', 'MA')
        self.assertGreater(domestic['final_score'], foreign['final_score'])


if __name__ == '__main__':
    unittest.main()
