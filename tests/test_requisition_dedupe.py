"""One ATS requisition is one job, whichever career site a relay picked up.

Fixture: Nokia's "SQL Developer & Database Administator", requisition 40412,
stored twice on 2026-10-14 (ids 1763 and 1765) from two Oracle Cloud HCM
career sites -- once with the company "Nokia", once with the career-site host
as the company. Pure functions first, then the scraper's `_job_exists` and
`_merge_duplicate` against the isolated test database, then the archive
script's choice of survivor.
"""

import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.dedupe import (  # noqa: E402
    company_looks_like_host, oracle_requisition_key, requisition_key,
    workday_requisition_key,
)

POD = 'https://fa-evmr-saasfaprod1.fa.ocs.oraclecloud.com'
NOKIA_CX = f'{POD}/hcmUI/CandidateExperience/en/sites/CX/job/40412'
NOKIA_CX_1 = f'{POD}/hcmUI/CandidateExperience/en/sites/CX_1/job/40412'
HOST_COMPANY = 'fa-evmr-saasfaprod1.fa.ocs.oraclecloud.com/CX'
TITLE = 'SQL Developer & Database Administator'
TAG = 'ReqDedupeTest'


class OracleRequisitionKeyTests(unittest.TestCase):
    def test_same_requisition_on_two_career_sites_is_one_job(self):
        self.assertEqual(oracle_requisition_key(NOKIA_CX), 'fa-evmr-saasfaprod1|40412')
        self.assertEqual(oracle_requisition_key(NOKIA_CX), oracle_requisition_key(NOKIA_CX_1))
        preview = f'{POD}/hcmUI/CandidateExperience/en/sites/CX/requisitions/preview/40412/'
        self.assertEqual(oracle_requisition_key(preview), oracle_requisition_key(NOKIA_CX))

    def test_different_requisition_at_the_same_employer_stays_different(self):
        self.assertNotEqual(oracle_requisition_key(NOKIA_CX),
                            oracle_requisition_key(NOKIA_CX.replace('40412', '40413')))

    def test_same_number_at_another_employer_stays_different(self):
        at_home = 'https://hdiy.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/CX/job/40412'
        self.assertNotEqual(oracle_requisition_key(NOKIA_CX), oracle_requisition_key(at_home))

    def test_urls_without_a_requisition_are_not_claimed(self):
        for url in (None, '', f'{POD}/hcmUI/CandidateExperience/en/sites/CX',
                    'https://boards.greenhouse.io/acme/jobs/40412',
                    'https://example.com/hcmUI/CandidateExperience/en/sites/CX/job/40412'):
            with self.subTest(url=url):
                self.assertIsNone(oracle_requisition_key(url))

    def test_generic_key_covers_workday_and_never_crosses_vendors(self):
        workday = 'https://hpe.wd5.myworkdayjobs.com/WFMathpe/job/Dallas/SRE-I_1203341'
        self.assertEqual(requisition_key(workday), f'workday|{workday_requisition_key(workday)}')
        self.assertEqual(requisition_key(NOKIA_CX), 'oracle|fa-evmr-saasfaprod1|40412')
        self.assertIsNone(requisition_key('https://boards.greenhouse.io/acme/jobs/1'))

    def test_hostname_company_detection(self):
        self.assertTrue(company_looks_like_host(HOST_COMPANY))
        self.assertTrue(company_looks_like_host('hdiy.fa.us2.oraclecloud.com'))
        for name in ('Nokia', 'Amazon.com', 'Booz Allen Hamilton', '', None):
            with self.subTest(name=name):
                self.assertFalse(company_looks_like_host(name))


def _now():
    return datetime.now(timezone.utc)


class StoredDuplicateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from backend.app import app, db
        cls.app, cls.db = app, db
        cls.ctx = app.app_context()
        cls.ctx.push()
        db.create_all()

    @classmethod
    def tearDownClass(cls):
        cls.db.session.rollback()
        cls.ctx.pop()

    def setUp(self):
        self._clear()

    def tearDown(self):
        self.db.session.rollback()
        self._clear()

    def _clear(self):
        from backend.models import Job
        for job in Job.query.filter(Job.title.like(f'{TAG}%')).all():
            self.db.session.delete(job)
        self.db.session.commit()

    def _store(self, url, company, **extra):
        from backend.models import Job
        from services.dedupe import build_dedupe_key
        job = Job(title=f'{TAG} {TITLE}', company=company, location='United States',
                  source='freehire', job_url=url, application_url=url,
                  application_url_status='verified', description='x' * 900,
                  date_posted=_now() - timedelta(days=13), first_seen=_now(),
                  last_seen=_now(), date_scraped=_now(), **extra)
        job.dedupe_key = build_dedupe_key(job)
        self.db.session.add(job)
        self.db.session.commit()
        return job

    def _manager(self):
        from scrapers.job_scraper_manager import JobScraperManager
        return JobScraperManager(self.db.session, min_match_score=0)

    def _listing(self, url, company):
        return {'title': f'{TAG} {TITLE}', 'company': company, 'location': 'United States',
                'job_url': url, 'application_url': url, 'external_id': f'{TAG}-{company}'}

    def test_second_career_site_finds_the_stored_posting(self):
        stored = self._store(NOKIA_CX, HOST_COMPANY)
        found = self._manager()._job_exists('freehire', self._listing(NOKIA_CX_1, 'Nokia'))
        self.assertIsNotNone(found)
        self.assertEqual(found.id, stored.id)

    def test_a_different_requisition_is_not_merged(self):
        self._store(NOKIA_CX, 'Nokia')
        other = self._listing(NOKIA_CX.replace('40412', '40413'), 'Nokia')
        other['title'] = f'{TAG} Network Engineer'
        self.assertIsNone(self._manager()._job_exists('freehire', other))

    def test_merge_replaces_a_hostname_company_with_the_real_name(self):
        stored = self._store(NOKIA_CX, HOST_COMPANY)
        self._manager()._merge_duplicate(stored, self._listing(NOKIA_CX_1, 'Nokia'), 'freehire')
        self.assertEqual(stored.company, 'Nokia')
        self.assertTrue(stored.dedupe_key.startswith('nokia|'))
        self.assertIn(NOKIA_CX_1, stored.alt_source_urls)

    def test_merge_never_replaces_a_real_name(self):
        stored = self._store(NOKIA_CX, 'Nokia')
        self._manager()._merge_duplicate(stored, self._listing(NOKIA_CX_1, HOST_COMPANY), 'freehire')
        self.assertEqual(stored.company, 'Nokia')

    def test_archive_script_keeps_the_named_row_and_the_users_row(self):
        from scripts.dedupe_existing import _requisition_key, _survivor_sort_key
        host_row = self._store(NOKIA_CX, HOST_COMPANY)
        named_row = self._store(NOKIA_CX_1, 'Nokia')
        self.assertEqual(_requisition_key(host_row), _requisition_key(named_row))
        self.assertEqual(sorted([host_row, named_row], key=_survivor_sort_key)[0].id,
                         named_row.id)
        # A row the user favourited or applied from stays the visible one,
        # whichever copy has the better metadata.
        host_row.is_favorite = True
        self.assertEqual(sorted([host_row, named_row], key=_survivor_sort_key)[0].id,
                         host_row.id)


    def test_unmerge_is_the_exact_inverse_of_the_merge(self):
        import json
        from scripts.dedupe_existing import unmerge
        other = 'https://elsewhere.example/job/1'
        keeper = self._store(NOKIA_CX_1, 'Nokia')
        loser = self._store(NOKIA_CX, HOST_COMPANY, duplicate_of_id=keeper.id, is_hidden=True)
        # Both stored shapes: the script's dicts and _merge_duplicate's strings.
        keeper.alt_source_urls = json.dumps([
            {'source': 'freehire', 'url': NOKIA_CX, 'location': 'United States'},
            NOKIA_CX, other])
        unmerge(loser, keeper)
        self.assertIsNone(loser.duplicate_of_id)
        self.assertFalse(loser.is_hidden)
        self.assertEqual(json.loads(keeper.alt_source_urls), [other])
        # Nothing to remove leaves the column as it was before any merge.
        loser.duplicate_of_id = keeper.id
        keeper.alt_source_urls = json.dumps([NOKIA_CX])
        unmerge(loser, keeper)
        self.assertIsNone(keeper.alt_source_urls)

    def test_unmerge_refuses_a_row_archived_elsewhere(self):
        from scripts.dedupe_existing import unmerge
        keeper = self._store(NOKIA_CX_1, 'Nokia')
        loser = self._store(NOKIA_CX, HOST_COMPANY)
        with self.assertRaises(ValueError):
            unmerge(loser, keeper)

    def test_rescore_never_unhides_an_archived_duplicate(self):
        from backend.models import Preference, WatchlistCompany, Job
        from services.rescore import rescore_jobs
        keeper = self._store(NOKIA_CX_1, 'Nokia')
        archived = self._store(NOKIA_CX, HOST_COMPANY, duplicate_of_id=keeper.id,
                               is_hidden=True)
        plain = self._store(NOKIA_CX.replace('40412', '40413'), 'Nokia', is_hidden=True)
        models = {'Job': Job, 'WatchlistCompany': WatchlistCompany, 'Preference': Preference}
        rescore_jobs(self.db.session, models, [keeper, archived, plain], with_industry=False)
        self.assertTrue(archived.is_hidden)
        # The existing rule is unchanged for rows that are not duplicates:
        # `plain` scores exactly like `keeper`, so it gets the same visibility.
        self.assertFalse(keeper.is_hidden)
        self.assertEqual(plain.is_hidden, keeper.is_hidden)


if __name__ == '__main__':
    unittest.main()
