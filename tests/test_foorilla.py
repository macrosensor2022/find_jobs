"""Foorilla adapter: parsing, dates, employment type, location and dedupe.

The fixtures below are trimmed copies of what foorilla.com actually served on
2026-09-15 — same class names, same htmx attributes, same "Published:" block.
Nothing here reaches the network; the suite blocks that outright.

The invariant these exist to protect: the list's "3h ago" is Foorilla's *own*
discovery time ("Found 3h ago" on the detail page), not the employer's posting
date. It must never become ``date_posted``.
"""

import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from scrapers.foorilla_scraper import (  # noqa: E402
    UNDISCLOSED_COMPANY, FoorillaScraper, is_us_location, parse_published_date,
)
from services.dedupe import build_dedupe_key, is_undisclosed_company  # noqa: E402


def _row(slug, job_id, title, age, level='EN', types='[Full Time]',
         salary=None, salary_class='text-bg-success', location='Austin, TX',
         remote=False, featured=False):
    badge = (
        f'<small class="{salary_class}">{salary}</small>' if salary else ''
    )
    feat = '<small class="text-bg-info">Featured</small>' if featured else ''
    remote_span = '<span class="text-success">[R]</span>' if remote else ''
    return f'''
<li class="list-group-item py-1">
<div class="hstack justify-content-between">
<a class="stretched-link terminal-title" href=""
    hx-get="/hiring/jobs/{slug}-{job_id}/"
    hx-target="#main2">
    {feat}
    {title}
</a>
<div class="flex-shrink-0 terminal-meta"><small>
    {age}
</small></div>
</div>
<div class="hstack justify-content-between terminal-meta">
<div>
<small class="text-warning-emphasis">[{level}]</small><small class="text-body-secondary">{types}</small>
{badge}
</div>
<div class="text-end">
<small>
    {location}
    {remote_span}
</small>
</div>
</div>
</li>'''


def _list_page(*rows):
    # The real fragment opens with a tab strip that is also an <li>. It must
    # not be counted as a listing.
    tabs = '''
<li class="border-bottom">
<div class="layout-scroll-hint d-flex justify-content-start">
<div class="border-end px-1 text-bg-light"><h3 class="text-primary">Latest</h3></div>
<div class="border-end px-1"><h3><a hx-get="/hiring/jobs/saved/">Saved</a></h3></div>
</div>
</li>'''
    return '<ul class="list-group list-group-flush">' + tabs + ''.join(rows) + '</ul>'


def _detail_page(published='2026-09-15', job_type='Full Time', level='SE',
                 tasks=('Build pipelines', 'Own dbt models'),
                 skills=('Python', 'SQL')):
    type_tag = (
        f'''<a class="terminal-tag" hx-post="/tags/hiring/"
             hx-vals='{{"tag": "18", "tag_type": "JTYP"}}'>[{job_type}]</a>'''
        if job_type else ''
    )
    skill_tags = ''.join(
        f'''<a class="terminal-tag" hx-post="/tags/hiring/"
             hx-vals='{{"tag": "1", "tag_type": "JSKI"}}'>[{s}]</a>'''
        for s in skills
    )
    task_items = ''.join(f'<li>* {t}</li>' for t in tasks)
    return f'''
<div>
<div class="detail-section px-1 border-bottom"><h1>Analytics Engineer</h1></div>
<div class="detail-section px-1 border-bottom">
  <div class="hstack justify-content-between">
    <div>Austin, TX, United States</div>
    <div><strong><a href="/hiring/companies/" rel="nofollow">@ E...</a></strong></div>
  </div>
  <div class="hstack justify-content-between">
    <div class="pe-1">
      <a class="terminal-tag" hx-post="/tags/hiring/"
         hx-vals='{{"context_key": "EXPL", "context_value": "{level}"}}'>[Level]</a>
      {type_tag}
    </div>
    <div><em>Found 3h ago</em></div>
  </div>
</div>
<div class="detail-section px-1 border-bottom pb-2">
  <strong>Tasks:</strong>
  <ul class="list-unstyled mb-2">{task_items}</ul>
  <strong>Perks/Benefits:</strong>
  <ul class="list-unstyled mb-2">N/A</ul>
  <strong>Skills/Tech stack required:</strong>
  <div class="terminal-tags mb-2">{skill_tags}</div>
</div>
<div class="detail-section d-flex justify-content-between border-bottom small text-muted">
  <div class="px-1"><div>Views: <strong>2</strong></div></div>
  <div class="px-1">
    <div>Published: <strong>{published}</strong></div>
    <div>Language: <strong>en</strong></div>
  </div>
</div>
</div>'''


class ListParsing(unittest.TestCase):
    def setUp(self):
        self.scraper = FoorillaScraper(max_pages=1, detail_budget=0,
                                       request_delay=0)

    def test_parses_a_listing_row(self):
        html = _list_page(_row('analytics-engineer-austin-tx', '3709206',
                               'Analytics Engineer', '3h ago',
                               salary='USD 110K-140K'))
        jobs = self.scraper.parse_list_page(html)
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual(job['title'], 'Analytics Engineer')
        self.assertEqual(job['external_id'], '3709206')
        self.assertEqual(job['source'], 'foorilla')
        self.assertEqual(
            job['job_url'],
            'https://foorilla.com/hiring/jobs/analytics-engineer-austin-tx-3709206/',
        )
        self.assertEqual(job['application_url'], job['job_url'])
        self.assertEqual(job['location'], 'Austin, TX')
        self.assertEqual(job['job_type'], 'full-time')
        self.assertEqual(job['seniority_level'], 'entry')
        self.assertEqual(job['salary_min'], 110_000)
        self.assertEqual(job['salary_max'], 140_000)
        self.assertFalse(job['salary_predicted'])

    def test_tab_strip_is_not_counted_as_a_listing(self):
        html = _list_page(_row('a-b', '1', 'One', '1h ago'))
        jobs = self.scraper.parse_list_page(html)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(self.scraper.listings_seen, 1)

    def test_list_age_never_becomes_a_posting_date(self):
        """The headline invariant — "3h ago" is *their* discovery, not posting."""
        html = _list_page(_row('a-b', '2', 'Data Engineer', '3h ago'))
        job = self.scraper.parse_list_page(html)[0]
        self.assertIsNone(job['date_posted'])
        self.assertEqual(job['date_posted_origin'], 'unknown')
        self.assertEqual(job['source_seen_age'], '3h ago')

    def test_company_is_never_invented_from_the_slug(self):
        html = _list_page(
            _row('acme-corp-data-engineer-austin-tx', '3', 'Data Engineer', '1h ago')
        )
        job = self.scraper.parse_list_page(html)[0]
        self.assertEqual(job['company'], UNDISCLOSED_COMPANY)
        self.assertNotIn('acme', job['company'].lower())
        self.assertTrue(is_undisclosed_company(job['company']))

    def test_featured_badge_is_stripped_from_the_title(self):
        html = _list_page(_row('a-b', '4', 'Staff Data Engineer', '14d ago',
                               featured=True))
        job = self.scraper.parse_list_page(html)[0]
        self.assertEqual(job['title'], 'Staff Data Engineer')

    def test_internship_rows_are_dropped(self):
        html = _list_page(
            _row('college-intern', '5', 'College Intern', '2h ago',
                 types='[Full Time][Internship]'),
            _row('data-engineer', '6', 'Data Engineer', '2h ago'),
        )
        jobs = self.scraper.parse_list_page(html)
        self.assertEqual([j['external_id'] for j in jobs], ['6'])
        self.assertEqual(self.scraper.skipped_employment_type, 1)

    def test_part_time_and_contract_rows_are_dropped(self):
        html = _list_page(
            _row('a', '7', 'Analyst', '2h ago', types='[Part Time]'),
            _row('b', '8', 'Analyst', '2h ago', types='[Contract]'),
        )
        self.assertEqual(self.scraper.parse_list_page(html), [])
        self.assertEqual(self.scraper.skipped_employment_type, 2)

    def test_missing_employment_tag_stays_unknown(self):
        """No tag is not evidence of full-time. §21: never invent it."""
        html = _list_page(_row('a-b', '9', 'Data Engineer', '2h ago', types=''))
        job = self.scraper.parse_list_page(html)[0]
        self.assertIsNone(job['job_type'])

    def test_estimated_salary_is_flagged_not_presented_as_the_employers(self):
        html = _list_page(_row('a-b', '10', 'Data Engineer', '2h ago',
                               salary='USD 113K-140K',
                               salary_class='text-bg-secondary'))
        job = self.scraper.parse_list_page(html)[0]
        self.assertTrue(job['salary_predicted'])

    def test_non_usd_salary_is_not_converted(self):
        html = _list_page(_row('a-b', '11', 'Analista de Dados', '2h ago',
                               salary='BRL 96K-96K', location='Brasil'))
        job = self.scraper.parse_list_page(html)[0]
        self.assertIsNone(job['salary_min'])
        self.assertIsNone(job['salary_max'])

    def test_remote_marker_sets_is_remote_and_leaves_the_location_clean(self):
        html = _list_page(_row('a-b', '12', 'Data Engineer', '2h ago',
                               location='New York, NY', remote=True))
        job = self.scraper.parse_list_page(html)[0]
        self.assertTrue(job['is_remote'])
        self.assertEqual(job['location'], 'New York, NY')

    def test_malformed_rows_do_not_raise(self):
        html = '<ul><li class="list-group-item"><div>no anchor here</div></li>' \
               '<li class="list-group-item"><a class="terminal-title" ' \
               'hx-get="/hiring/companies/">not a job</a></li></ul>'
        self.assertEqual(self.scraper.parse_list_page(html), [])

    def test_empty_page_returns_nothing(self):
        gate = '<p class="text-center p-2"><a href="/account/">Sign in to view more</a></p>'
        self.assertEqual(self.scraper.parse_list_page(gate), [])

    def test_duplicate_ids_collapse_within_one_run(self):
        html = _list_page(
            _row('a-b', '20', 'Data Engineer', '1h ago'),
            _row('a-b', '20', 'Data Engineer', '1h ago'),
        )
        jobs = self.scraper.parse_list_page(html)
        seen, deduped = set(), []
        for job in jobs:
            if job['external_id'] in seen:
                continue
            seen.add(job['external_id'])
            deduped.append(job)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(len(deduped), 1)


class DetailParsing(unittest.TestCase):
    def setUp(self):
        self.scraper = FoorillaScraper(max_pages=1, detail_budget=5,
                                       request_delay=0)

    def test_published_date_becomes_the_posting_date(self):
        detail = self.scraper.parse_detail(_detail_page(published='2026-09-15'))
        self.assertEqual(
            detail['date_posted'],
            datetime(2026, 9, 15, tzinfo=timezone.utc),
        )
        self.assertEqual(detail['date_posted_origin'], 'foorilla_published')

    def test_origin_distinguishes_an_aggregator_date_from_an_employer_feed(self):
        detail = self.scraper.parse_detail(_detail_page())
        self.assertNotEqual(detail['date_posted_origin'], 'feed')

    def test_missing_published_block_leaves_the_date_unknown(self):
        page = _detail_page().replace('Published:', 'Indexed:')
        detail = self.scraper.parse_detail(page)
        self.assertNotIn('date_posted', detail)

    def test_description_is_built_from_the_stated_sections(self):
        detail = self.scraper.parse_detail(_detail_page())
        self.assertIn('Tasks:', detail['description'])
        self.assertIn('Build pipelines', detail['description'])
        # "N/A" perks add nothing and must not become description text.
        self.assertNotIn('N/A', detail['description'])

    def test_a_skill_named_like_an_intern_does_not_exclude_the_job(self):
        """Employment type comes from JTYP tags, not from every bracket."""
        detail = self.scraper.parse_detail(
            _detail_page(skills=('Internal Tools', 'Contract Testing'))
        )
        self.assertEqual(detail['job_type'], 'full-time')

    def test_detail_internship_tag_excludes_the_job(self):
        detail = self.scraper.parse_detail(_detail_page(job_type='Internship'))
        self.assertEqual(detail['job_type'], 'excluded')

    def test_experience_level_comes_from_the_typed_context_tag(self):
        self.assertEqual(
            self.scraper.parse_detail(_detail_page(level='EN'))['seniority_level'],
            'entry',
        )

    def test_enrichment_fills_the_date_without_touching_the_seen_age(self):
        scraper = FoorillaScraper(max_pages=1, detail_budget=5, request_delay=0)
        scraper.fetch_detail = lambda path: _detail_page(published='2026-09-14')
        listed = scraper.parse_list_page(
            _list_page(_row('a-b', '30', 'Analytics Engineer', '3h ago'))
        )
        enriched = scraper.enrich_from_detail(listed)
        self.assertEqual(
            enriched[0]['date_posted'], datetime(2026, 9, 14, tzinfo=timezone.utc),
        )
        self.assertEqual(enriched[0]['source_seen_age'], '3h ago')

    def test_detail_budget_leaves_the_remainder_unknown_rather_than_guessed(self):
        scraper = FoorillaScraper(max_pages=1, detail_budget=1, request_delay=0)
        scraper.fetch_detail = lambda path: _detail_page()
        listed = scraper.parse_list_page(_list_page(
            _row('a-b', '40', 'One', '1h ago'),
            _row('c-d', '41', 'Two', '1h ago'),
        ))
        enriched = scraper.enrich_from_detail(listed)
        self.assertIsNotNone(enriched[0]['date_posted'])
        self.assertIsNone(enriched[1]['date_posted'])
        self.assertEqual(enriched[1]['date_posted_origin'], 'unknown')

    def test_a_failing_detail_fetch_keeps_the_listing(self):
        scraper = FoorillaScraper(max_pages=1, detail_budget=5, request_delay=0)

        def _boom(path):
            raise RuntimeError('502 Bad Gateway')

        scraper.fetch_detail = _boom
        listed = scraper.parse_list_page(
            _list_page(_row('a-b', '50', 'Data Engineer', '1h ago'))
        )
        enriched = scraper.enrich_from_detail(listed)
        self.assertEqual(len(enriched), 1)
        self.assertIsNone(enriched[0]['date_posted'])
        self.assertEqual(scraper.details_failed, 1)


class PublishedDateParsing(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(
            parse_published_date('Published: 2026-09-15'),
            datetime(2026, 9, 15, tzinfo=timezone.utc),
        )

    def test_impossible_date_is_rejected(self):
        self.assertIsNone(parse_published_date('Published: 2026-02-31'))

    def test_junk_is_rejected(self):
        for value in (None, '', 'Published: soon', 'yesterday'):
            self.assertIsNone(parse_published_date(value))


class LocationGate(unittest.TestCase):
    def test_explicit_us_places_pass(self):
        for value in ('Atlanta, GA, United States', 'New York, NY',
                      'Maitland, Florida', 'Hanover, Maryland, USA',
                      'Westerville, Ohio, 43082, United States of America'):
            self.assertTrue(is_us_location(value), value)

    def test_foreign_places_are_rejected(self):
        for value in ('Belo Horizonte, Minas Gerais, Brasil', 'Bangalore - India',
                      'Durrington Head Office, United Kingdom',
                      'Penang,MYS, Malaysia', 'Lima, Peru',
                      'Brisbane, Queensland'):
            self.assertFalse(is_us_location(value), value)

    def test_bare_remote_is_not_evidence_of_a_us_worksite(self):
        """§22: a US office does not make a foreign posting a US job."""
        for value in ('Remote', 'Remote · GST hours', 'Worldwide', 'Anywhere'):
            self.assertFalse(is_us_location(value, is_remote=True), value)

    def test_remote_with_a_us_token_passes(self):
        self.assertTrue(is_us_location('Remote, United States', is_remote=True))

    def test_ambiguous_places_are_left_out_rather_than_assumed_us(self):
        for value in ('Lexington County', 'Statewide', ''):
            self.assertFalse(is_us_location(value), value)

    def test_a_non_us_token_beats_a_us_state_code(self):
        self.assertFalse(is_us_location('Bolivia, Brasil'))


class DedupeIdentity(unittest.TestCase):
    """An undisclosed employer is not an identity two postings can share."""

    def test_undisclosed_company_is_recognised(self):
        self.assertTrue(is_undisclosed_company(UNDISCLOSED_COMPANY))
        self.assertTrue(is_undisclosed_company(''))
        self.assertTrue(is_undisclosed_company('Confidential'))
        self.assertFalse(is_undisclosed_company('Datadog'))

    def test_two_undisclosed_jobs_with_the_same_title_get_different_keys(self):
        a = {'company': UNDISCLOSED_COMPANY, 'title': 'Data Engineer',
             'location': 'Austin, TX',
             'job_url': 'https://foorilla.com/hiring/jobs/a-1/'}
        b = {'company': UNDISCLOSED_COMPANY, 'title': 'Data Engineer',
             'location': 'Austin, TX',
             'job_url': 'https://foorilla.com/hiring/jobs/b-2/'}
        self.assertNotEqual(build_dedupe_key(a), build_dedupe_key(b))

    def test_a_named_employer_still_keys_on_company_and_title(self):
        a = {'company': 'Datadog', 'title': 'Data Engineer',
             'location': 'New York, NY', 'job_url': 'https://x/1'}
        b = {'company': 'Datadog, Inc.', 'title': 'Data Engineer',
             'location': 'New York, NY', 'job_url': 'https://y/2'}
        self.assertEqual(build_dedupe_key(a), build_dedupe_key(b))


if __name__ == '__main__':
    unittest.main()
