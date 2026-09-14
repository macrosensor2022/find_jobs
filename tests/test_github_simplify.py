"""Unit tests for SimplifyJobs GitHub listing scraper (no network)."""

import unittest
from datetime import datetime, timezone

from scrapers.github_simplify_scraper import GithubNewGradScraper


SAMPLE = {
    "source": "Simplify",
    "category": "AI/ML/Data",
    "company_name": "Acme Analytics",
    "id": "test-de-001",
    "title": "Data Engineer New Grad",
    "active": True,
    "date_updated": int(datetime.now(timezone.utc).timestamp()),
    "date_posted": int(datetime.now(timezone.utc).timestamp()),
    "url": "https://example.com/jobs/de-new-grad",
    "locations": ["Boston, MA", "Remote"],
    "company_url": "https://simplify.jobs/c/Acme",
    "is_visible": True,
    "sponsorship": "Other",
    "degrees": ["Bachelor's"],
}


class TestGithubSimplify(unittest.TestCase):
    def setUp(self):
        self.scraper = GithubNewGradScraper()

    def test_parses_data_engineer_new_grad(self):
        job = self.scraper.parse_job_listing(SAMPLE)
        self.assertIsNotNone(job)
        self.assertEqual(job['title'], 'Data Engineer New Grad')
        self.assertEqual(job['company'], 'Acme Analytics')
        self.assertEqual(job['source'], 'github_newgrad')
        self.assertIn('Boston', job['location'])

    def test_drops_inactive(self):
        item = dict(SAMPLE, active=False)
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_drops_senior(self):
        item = dict(SAMPLE, title='Senior Data Engineer')
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_drops_excluded_state_when_one_is_configured(self):
        """The per-source exclusion still works when the user sets one.

        V2 clears the default exclusion list (it used to be CA/WA/OR for every
        search), so the exclusion has to be set explicitly here.
        """
        self.scraper.excluded_states = ['CA']
        item = dict(SAMPLE, locations=['San Francisco, CA'])
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_keeps_west_coast_by_default(self):
        item = dict(SAMPLE, locations=['San Francisco, CA'])
        job = self.scraper.parse_job_listing(item)
        self.assertIsNotNone(job)
        self.assertIn('San Francisco', job['location'])

    def test_drops_unrelated_swe(self):
        item = dict(SAMPLE, category='Software', title='iOS Engineer New Grad')
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_drops_internship_title(self):
        item = dict(SAMPLE, title='Data Engineer Intern')
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_drops_coop_title(self):
        item = dict(SAMPLE, title='Data Engineer Co-op')
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_marks_no_sponsorship(self):
        item = dict(SAMPLE, sponsorship='Does Not Offer Sponsorship')
        job = self.scraper.parse_job_listing(item)
        self.assertEqual(job.get('sponsorship_hint'), 'no_sponsorship')

    def test_drops_phd_title(self):
        item = dict(SAMPLE, title='Data Scientist / Computer Scientist PhD Graduate - Decision Systems')
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_drops_phd_degree_requirement(self):
        item = dict(SAMPLE, title='Modeler and Data Analyst', degrees=['Doctorate'])
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_drops_clearance_title(self):
        item = dict(SAMPLE, title='Data Scientist - Security Clearance Required')
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_drops_defense_intelligence_title(self):
        item = dict(SAMPLE, title='Software Engineering/ML/Data Scientist Graduate - Intelligence Systems')
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_drops_citizenship_sponsorship_field(self):
        item = dict(SAMPLE, sponsorship='US Citizenship Required')
        self.assertIsNone(self.scraper.parse_job_listing(item))

    def test_keeps_early_career_data_roles(self):
        for title in ('Data Engineer New Grad', 'Junior Data Engineer',
                      'Data Analyst - Data & Analytics', 'Associate Data Scientist'):
            item = dict(SAMPLE, title=title)
            self.assertIsNotNone(
                self.scraper.parse_job_listing(item),
                f'expected to keep: {title}',
            )


if __name__ == '__main__':
    unittest.main()
