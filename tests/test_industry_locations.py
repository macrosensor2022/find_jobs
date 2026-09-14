"""Industry and location taxonomies (V2 §6, §7).

Two behaviours these pin, both of which were wrong before V2:

* **Industry match order was non-deterministic.** ``services/industry._industries``
  built a ``set`` and returned ``list(seen)``, so the "first match wins" rule
  resolved against a hash-derived order. "Medical device software" could land
  in TECHNOLOGY, and a veterinary posting in HEALTHCARE.
* **Three states were excluded from every search.**
  ``EXCLUDED_STATES = ['CA', 'WA', 'OR']`` removed a large share of the AI/ML
  and software postings that V2 adds as target families.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import industries, locations  # noqa: E402
from config.settings import Config  # noqa: E402
from services.industry import classify_industry  # noqa: E402


class IndustryTaxonomyTests(unittest.TestCase):
    def test_match_order_covers_every_industry_exactly_once(self):
        self.assertEqual(len(industries.MATCH_ORDER), len(industries.ALL))
        self.assertEqual(len(set(industries.MATCH_ORDER)), len(industries.ALL))

    def test_match_order_is_deterministic_across_calls(self):
        from services.industry import _industries
        self.assertEqual(_industries(), _industries())
        self.assertEqual(_industries(), list(industries.MATCH_ORDER))

    def test_every_industry_has_a_label_and_signals(self):
        for key, cfg in industries.ALL.items():
            with self.subTest(industry=key):
                self.assertTrue(cfg['label'])
                self.assertTrue(cfg.get('signals'))

    def test_generic_sectors_are_matched_last(self):
        """Otherwise they swallow the specific sector the user cares about."""
        order = industries.MATCH_ORDER
        for specific, generic in (
            ('MEDICAL_DEVICES', 'HEALTHCARE'),
            ('ANIMAL_HEALTH', 'HEALTHCARE'),
            ('LABORATORY_DIAGNOSTICS', 'HEALTHCARE'),
            ('RAIL', 'LOGISTICS'),
            ('PORTS_SHIPPING', 'LOGISTICS'),
            ('INDUSTRIAL_AUTOMATION', 'MANUFACTURING'),
            ('UTILITIES', 'ENERGY'),
        ):
            with self.subTest(specific=specific):
                self.assertLess(
                    order.index(specific), order.index(generic),
                    f'{specific} must be checked before {generic}',
                )

    def test_v2_named_industries_are_all_present(self):
        """§6 names these explicitly; the pre-V2 list had none of them."""
        for key in ('MEDICAL_DEVICES', 'HEALTHCARE_TECHNOLOGY',
                    'ANIMAL_HEALTH', 'LABORATORY_DIAGNOSTICS', 'UTILITIES',
                    'SCIENTIFIC_INSTRUMENTATION', 'MARITIME', 'SHIPBUILDING',
                    'BUILDING_FACILITIES', 'WASTE_MANAGEMENT', 'PACKAGING',
                    'PAPER_PULP', 'BUILDING_MATERIALS', 'TRANSPORTATION',
                    'RAIL', 'PORTS_SHIPPING', 'METROLOGY',
                    'TESTING_INSPECTION', 'ENVIRONMENTAL_TESTING',
                    'INDUSTRIAL_TECHNOLOGY'):
            with self.subTest(industry=key):
                self.assertIn(key, industries.ALL)

    def test_stored_industry_keys_still_resolve(self):
        """Values already written to the database must keep their labels."""
        for key in ('TECHNOLOGY', 'HEALTHCARE', 'GOVERNMENT', 'CONSULTING',
                    'DEFENSE', 'FINANCE', 'LOGISTICS', 'CONSTRUCTION',
                    'INDUSTRIAL_AUTOMATION', 'EDUCATION', 'ENERGY', 'RETAIL',
                    'TELECOMMUNICATIONS', 'MANUFACTURING'):
            with self.subTest(industry=key):
                self.assertIn(key, industries.ALL)
                self.assertTrue(industries.label_for(key))

    def test_under_the_radar_is_not_a_competition_claim(self):
        """§6 is explicit: 'Underrated Industry', never 'Low competition'."""
        self.assertTrue(industries.is_under_the_radar('MEDICAL_DEVICES'))
        self.assertFalse(industries.is_under_the_radar('TECHNOLOGY'))
        result = classify_industry(
            title='Data Engineer',
            description='ETL for our medical device manufacturing line',
            company='Stryker',
        )
        blob = repr(result).lower()
        self.assertNotIn('low competition', blob)
        self.assertNotIn('less competitive', blob)


class IndustryClassificationTests(unittest.TestCase):
    CASES = [
        ('MEDICAL_DEVICES', 'Stryker',
         'Firmware for an implantable surgical instrument under ISO 13485'),
        ('ANIMAL_HEALTH', 'IDEXX',
         'Veterinary diagnostics for companion animal practices'),
        ('LABORATORY_DIAGNOSTICS', 'Quest',
         'LIMS for clinical laboratory specimen tracking'),
        ('UTILITIES', 'Central Maine Power',
         'Smart meter AMI data and outage management for our electric utility'),
        ('RAIL', 'Wabtec',
         'Positive train control and rolling stock telemetry for freight rail'),
        ('PORTS_SHIPPING', 'Port of Portland',
         'Container terminal cargo handling and port operations'),
        ('SHIPBUILDING', 'Bath Iron Works',
         'Shipyard naval architecture for submarine ship construction'),
        ('PAPER_PULP', 'Sappi',
         'Reporting for the pulp mill and papermaking converting operations'),
        ('METROLOGY', 'Fluke',
         'Calibration and metrology with traceability to NIST'),
        ('TESTING_INSPECTION', 'Intertek',
         'Third-party testing and conformity assessment, accredited laboratory'),
        ('WASTE_MANAGEMENT', 'Casella',
         'Solid waste collection, landfill and materials recovery'),
        ('PACKAGING', 'Sonoco',
         'Corrugated and folding carton packaging line data'),
        ('INSURANCE', 'Liberty Mutual',
         'Underwriting, actuarial and claims processing analytics'),
        ('AGRICULTURE', 'AGCO',
         'Precision agriculture and agronomy crop science data'),
        ('AEROSPACE', 'Collins Aerospace',
         'Avionics and aircraft flight systems under AS9100'),
    ]

    def test_each_target_industry_is_recognised(self):
        for expected, company, description in self.CASES:
            with self.subTest(industry=expected):
                result = classify_industry(
                    title='Data Engineer', description=description,
                    company=company,
                )
                self.assertEqual(result['industry'], expected)

    def test_classification_carries_its_evidence(self):
        result = classify_industry(
            title='Data Engineer',
            description='ETL for our medical device manufacturing line',
            company='Stryker',
        )
        self.assertTrue(result['evidence'])
        self.assertTrue(result['matched_phrase'])

    def test_no_evidence_means_unknown_not_a_guess(self):
        result = classify_industry(
            title='Data Engineer', description='Build pipelines.', company='Acme',
        )
        self.assertEqual(result['industry'], 'UNKNOWN')
        self.assertEqual(result['evidence'], [])


class LocationGroupTests(unittest.TestCase):
    def test_v2_named_states_all_have_groups(self):
        """§7 names these markets explicitly."""
        wanted = {
            'ME': ['Portland', 'Westbrook', 'Bangor', 'Augusta'],
            'NH': ['Manchester', 'Nashua'],
            'VT': ['Burlington'],
            'WI': ['Green Bay', 'Appleton', 'Oshkosh', 'Milwaukee',
                   'Menomonee Falls'],
            'IA': ['Cedar Rapids', 'Des Moines', 'Oskaloosa'],
            'OH': ['Toledo', 'Dayton', 'Akron', 'Cleveland', 'East Liberty',
                   'Wadsworth'],
            'MI': ['Grand Rapids', 'Lansing', 'Kalamazoo', 'Detroit'],
            'IN': ['Fort Wayne', 'Indianapolis', 'South Bend'],
            'NE': ['Omaha', 'Lincoln'],
            'CO': ['Colorado Springs', 'Fort Collins'],
            'AL': ['Huntsville', 'Birmingham'],
            'TN': ['Knoxville', 'Chattanooga'],
            'NC': ['Raleigh', 'Greensboro', 'Wilmington'],
            'OK': ['Tulsa', 'Oklahoma City'],
            'SD': ['Sioux Falls'],
            'ND': ['Fargo'],
            'PA': ['Pittsburgh', 'Harrisburg', 'Allentown'],
        }
        by_state = {}
        for group in locations.LOCATION_GROUPS:
            state = locations.state_for(group)
            by_state.setdefault(state, []).extend(locations.cities_for(group))
        for state, cities in wanted.items():
            for city in cities:
                with self.subTest(city=f'{city}, {state}'):
                    self.assertIn(city, by_state.get(state, []))

    def test_nationwide_is_supported(self):
        """§7: 'Also support nationwide US search.'"""
        self.assertIn('United States', locations.cities_for('NATIONWIDE'))

    def test_major_metros_are_a_group_not_a_hard_coded_default(self):
        metros = locations.cities_for('MAJOR_METROS')
        for city in ('Boston', 'New York', 'San Francisco', 'Seattle',
                     'Austin', 'Los Angeles'):
            self.assertIn(city, metros)

    def test_search_locations_qualify_cities_with_their_state(self):
        """'Columbus' is in both the OH and IN lists — it must be unambiguous."""
        search = locations.search_locations()
        self.assertIn('Columbus, OH', search)
        self.assertIn('Columbus, IN', search)
        self.assertIn('Portland, ME', search)

    def test_search_locations_are_unique(self):
        search = locations.search_locations()
        self.assertEqual(len(search), len(set(search)))

    def test_match_tokens_include_cities_states_and_codes(self):
        tokens = locations.match_tokens()
        for token in ('Green Bay', 'Wisconsin', 'WI', 'Cedar Rapids', 'Iowa'):
            with self.subTest(token=token):
                self.assertIn(token, tokens)


class ExclusionPolicyTests(unittest.TestCase):
    def test_no_state_is_excluded_by_default(self):
        """The blanket CA/WA/OR exclusion removed most AI/ML and SWE supply."""
        self.assertEqual(Config.EXCLUDED_STATES, [])

    def test_west_coast_states_are_reachable(self):
        for state in ('CA', 'WA', 'OR'):
            with self.subTest(state=state):
                self.assertNotIn(state, Config.EXCLUDED_STATES)

    def test_config_exposes_groups_for_user_selection(self):
        self.assertTrue(Config.ENABLED_LOCATION_GROUPS)
        for group in Config.ENABLED_LOCATION_GROUPS:
            self.assertIn(group, Config.LOCATION_GROUP_LABELS)

    def test_discovery_locations_are_populated(self):
        self.assertGreater(len(Config.DISCOVERY_LOCATIONS), 50)


if __name__ == '__main__':
    unittest.main()
