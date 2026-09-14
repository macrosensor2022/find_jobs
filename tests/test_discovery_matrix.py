"""The discovery matrix: career family x industry x location (Phase 6).

The scheduler searched ``Config.SEARCH_KEYWORDS[:12]`` — twelve hand-written
Data Engineering phrases. Database / Data Platform and Cloud / Infrastructure
had **no query terms at all**, which is the whole reason each showed a single
job in a pool of 882. Those jobs exist; we were not asking for them.

Two properties carry that fix, and both are easy to regress:

1. **Query variants are ordered family-major.** Grouping them by family meant
   any truncating caller got Data Engineering and Analytics only. The first
   seven terms must now name seven different families.
2. **Every run searches every family.** Taking the next N terms from one flat
   list covered four of seven families per run, and whichever family sat past
   the cursor waited its turn. Selection is per-family instead.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import careers, industries, locations  # noqa: E402
from config.settings import Config  # noqa: E402
from services import discovery  # noqa: E402

FAMILY_COUNT = len(careers.families())


def owner_of(term):
    for family in careers.families():
        if term in careers.CAREER_FAMILIES[family]['query_variants']:
            return family
    return None


# ---------------------------------------------------------------------------
# Query-variant ordering
# ---------------------------------------------------------------------------
class VariantOrderingTests(unittest.TestCase):
    def test_first_terms_cover_every_family(self):
        """The regression that starved Database and Cloud."""
        terms = careers.all_query_variants()
        families = {owner_of(t) for t in terms[:FAMILY_COUNT]}
        self.assertEqual(len(families), FAMILY_COUNT)
        self.assertNotIn(None, families)

    def test_a_truncated_slice_still_covers_every_family(self):
        terms = Config.SEARCH_KEYWORDS[:12]
        self.assertEqual(len({owner_of(t) for t in terms} - {None}),
                         FAMILY_COUNT)

    def test_config_keywords_come_from_the_taxonomy(self):
        self.assertEqual(Config.SEARCH_KEYWORDS, careers.all_query_variants())

    def test_database_and_cloud_terms_exist(self):
        joined = ' '.join(Config.SEARCH_KEYWORDS).lower()
        for term in ('database engineer', 'sql developer',
                     'database administrator'):
            self.assertIn(term, joined)
        for term in ('cloud engineer', 'devops engineer',
                     'infrastructure engineer', 'site reliability engineer'):
            self.assertIn(term, joined)

    def test_variants_are_unique(self):
        terms = careers.all_query_variants()
        self.assertEqual(len(terms), len(set(terms)))

    def test_grouped_order_is_still_available(self):
        grouped = careers.all_query_variants(interleave=False)
        self.assertEqual(sorted(grouped), sorted(careers.all_query_variants()))
        # Grouped means the first family's variants come first.
        first = careers.families()[0]
        self.assertEqual(owner_of(grouped[0]), first)
        self.assertEqual(owner_of(grouped[1]), first)


# ---------------------------------------------------------------------------
# The matrix
# ---------------------------------------------------------------------------
class MatrixTests(unittest.TestCase):
    def test_matrix_is_family_x_industry_x_location(self):
        matrix = discovery.build_matrix(
            selected_families=['DATA_ENGINEERING', 'CLOUD_INFRASTRUCTURE'],
            selected_industries=['MANUFACTURING', 'INSURANCE'],
            selected_locations=['Green Bay, WI', 'Cedar Rapids, IA'])
        self.assertEqual(len(matrix), 2 * 2 * 2)
        self.assertEqual({m['family'] for m in matrix},
                         {'DATA_ENGINEERING', 'CLOUD_INFRASTRUCTURE'})
        self.assertEqual({m['industry'] for m in matrix},
                         {'MANUFACTURING', 'INSURANCE'})

    def test_matrix_size_matches_the_built_matrix(self):
        args = dict(selected_families=['DATA_ENGINEERING'],
                    selected_industries=['MANUFACTURING', 'RAIL'],
                    selected_locations=['Toledo, OH'])
        self.assertEqual(discovery.matrix_size(**args),
                         len(discovery.build_matrix(**args)))

    def test_full_matrix_spans_the_whole_taxonomy(self):
        report = discovery.coverage_report()
        self.assertEqual(report['families'], FAMILY_COUNT)
        self.assertEqual(report['industries'], len(industries.keys()))
        self.assertEqual(report['locations'],
                         len(locations.search_locations()))
        self.assertGreater(report['combinations'], 10000)

    def test_every_family_contributes_terms(self):
        report = discovery.coverage_report()
        for family, count in report['terms_by_family'].items():
            with self.subTest(family=family):
                self.assertGreaterEqual(count, 5)


# ---------------------------------------------------------------------------
# The rotating plan
# ---------------------------------------------------------------------------
class QueryPlanTests(unittest.TestCase):
    def test_a_single_run_covers_every_family(self):
        plan = discovery.query_plan(cursor=0, budget=24)
        self.assertEqual(len(plan['coverage']), FAMILY_COUNT)

    def test_no_family_starves_over_many_runs(self):
        """The bug this module exists to fix, asserted over a long horizon."""
        cursor, missed = 0, []
        for run in range(40):
            plan = discovery.query_plan(cursor=cursor, budget=24)
            if len(plan['coverage']) < FAMILY_COUNT:
                missed.append(run)
            cursor = plan['next_cursor']
        self.assertEqual(missed, [])

    def test_rotation_eventually_uses_every_term(self):
        cursor, seen = 0, set()
        for _ in range(40):
            plan = discovery.query_plan(cursor=cursor, budget=24)
            seen.update(plan['terms'])
            cursor = plan['next_cursor']
        self.assertEqual(seen, set(careers.all_query_variants()))

    def test_consecutive_runs_choose_different_terms(self):
        first = discovery.query_plan(cursor=0, budget=24)
        second = discovery.query_plan(cursor=first['next_cursor'], budget=24)
        self.assertNotEqual(first['terms'], second['terms'])

    def test_locations_rotate_through_the_small_markets(self):
        cursor, seen = 0, set()
        for _ in range(30):
            plan = discovery.query_plan(cursor=cursor, budget=24)
            seen.update(plan['locations'])
            cursor = plan['next_cursor']
        # Beyond the two anchors, real small markets must appear.
        self.assertGreater(len(seen - set(discovery.ANCHOR_LOCATIONS)), 10)

    def test_anchor_locations_are_always_present(self):
        for cursor in (0, 7, 53, 199):
            with self.subTest(cursor=cursor):
                plan = discovery.query_plan(cursor=cursor, budget=24)
                for anchor in discovery.ANCHOR_LOCATIONS:
                    self.assertIn(anchor, plan['locations'])

    def test_plan_is_deterministic(self):
        a = discovery.query_plan(cursor=11, budget=24)
        b = discovery.query_plan(cursor=11, budget=24)
        self.assertEqual(a['terms'], b['terms'])
        self.assertEqual(a['locations'], b['locations'])

    def test_pairs_are_the_cross_product(self):
        plan = discovery.query_plan(cursor=0, budget=24)
        self.assertEqual(len(plan['pairs']),
                         len(plan['terms']) * len(plan['locations']))
        for term, location in plan['pairs']:
            self.assertIn(term, plan['terms'])
            self.assertIn(location, plan['locations'])

    def test_small_budget_still_covers_every_family(self):
        """Coverage beats budget: a lane may never be skipped to save calls."""
        for budget in (1, 4, 7, 12):
            with self.subTest(budget=budget):
                plan = discovery.query_plan(cursor=0, budget=budget)
                self.assertEqual(len(plan['coverage']), FAMILY_COUNT)

    def test_a_narrowed_family_selection_is_honoured(self):
        plan = discovery.query_plan(
            cursor=0, budget=24,
            selected_families=['CLOUD_INFRASTRUCTURE'])
        self.assertEqual(set(plan['coverage']), {'CLOUD_INFRASTRUCTURE'})
        for term in plan['terms']:
            self.assertEqual(owner_of(term), 'CLOUD_INFRASTRUCTURE')

    def test_an_empty_family_selection_returns_an_empty_plan(self):
        plan = discovery.query_plan(cursor=0, budget=24, selected_families=[])
        self.assertEqual(plan['terms'], [])
        self.assertEqual(plan['pairs'], [])

    def test_unknown_family_names_are_ignored_not_fatal(self):
        plan = discovery.query_plan(
            cursor=0, budget=24,
            selected_families=['NOT_A_FAMILY', 'DATA_ENGINEERING'])
        self.assertEqual(set(plan['coverage']), {'DATA_ENGINEERING'})

    def test_cursor_advances(self):
        plan = discovery.query_plan(cursor=5, budget=24)
        self.assertGreater(plan['next_cursor'], plan['cursor'])

    def test_plan_never_invents_a_company_or_url(self):
        plan = discovery.query_plan(cursor=0, budget=24)
        blob = repr(plan)
        self.assertNotIn('http', blob)
        for term in plan['terms']:
            self.assertIn(term, careers.all_query_variants())
        for location in plan['locations']:
            self.assertTrue(
                location in discovery.ANCHOR_LOCATIONS
                or location in locations.search_locations())


# ---------------------------------------------------------------------------
# Cursor persistence
# ---------------------------------------------------------------------------
class CursorTests(unittest.TestCase):
    class FakeRow:
        def __init__(self, parsed):
            self.parsed = parsed
            self.value = None

    class FakePreference:
        rows = {}

        class query:
            @staticmethod
            def filter_by(key=None):
                class R:
                    @staticmethod
                    def first():
                        return CursorTests.FakePreference.rows.get(key)
                return R

    def setUp(self):
        self.FakePreference.rows = {}

    def test_missing_cursor_starts_at_zero(self):
        self.assertEqual(discovery.load_cursor(self.FakePreference), 0)

    def test_stored_cursor_is_read(self):
        self.FakePreference.rows[discovery.CURSOR_KEY] = self.FakeRow(
            {'cursor': 12})
        self.assertEqual(discovery.load_cursor(self.FakePreference), 12)

    def test_a_bare_integer_is_accepted(self):
        self.FakePreference.rows[discovery.CURSOR_KEY] = self.FakeRow(7)
        self.assertEqual(discovery.load_cursor(self.FakePreference), 7)

    def test_corrupt_cursor_falls_back_to_zero(self):
        for bad in ('nonsense', None, {'cursor': 'x'}, [1, 2]):
            with self.subTest(bad=bad):
                self.FakePreference.rows[discovery.CURSOR_KEY] = self.FakeRow(bad)
                self.assertEqual(discovery.load_cursor(self.FakePreference), 0)

    def test_negative_cursor_is_clamped(self):
        self.FakePreference.rows[discovery.CURSOR_KEY] = self.FakeRow(
            {'cursor': -5})
        self.assertEqual(discovery.load_cursor(self.FakePreference), 0)


class SchedulerWiringTests(unittest.TestCase):
    def test_scheduler_uses_the_rotating_plan(self):
        """Guards against a silent revert to SEARCH_KEYWORDS[:12]."""
        import inspect

        import backend.scheduler as scheduler
        source = inspect.getsource(scheduler)
        self.assertIn('discovery.next_plan', source)
        self.assertIn("plan['terms']", source)

    def test_scheduler_enriches_after_scraping(self):
        """Automation requirement: a run must discover *and* enrich, so new
        stubs do not sit provisional until someone runs a script."""
        import inspect

        import backend.scheduler as scheduler
        source = inspect.getsource(scheduler)
        self.assertIn('enrich_jobs', source)
        self.assertIn('ENRICHMENT_BUDGET_PER_RUN', source)

    def test_enrichment_failure_cannot_abort_a_run(self):
        """One refused tenant must not cost us the whole scheduled run."""
        import inspect

        import backend.scheduler as scheduler
        source = inspect.getsource(scheduler)
        block = source[source.index('from services.enrichment import'):]
        self.assertIn('except Exception', block[:900])

    def test_discovery_module_writes_no_job_rows(self):
        import inspect

        import services.discovery as module
        source = inspect.getsource(module)
        for banned in ('session.delete', 'Job(', 'DELETE FROM', 'DROP TABLE'):
            self.assertNotIn(banned, source)


if __name__ == '__main__':
    unittest.main()
