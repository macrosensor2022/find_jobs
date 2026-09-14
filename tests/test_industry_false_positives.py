"""Industry classification quality: the false positives found by audit.

Two layers of protection, added in response to two separate defect classes
found in the stored pool. Both are pinned here with the actual text that broke
them, so a future taxonomy edit cannot quietly reintroduce either.

**Layer 1 — word boundaries.** Plain ``sig in text`` matched signals inside
unrelated words. ``ore`` matched "m*ore*", "c*ore*", "bef*ore*" and "st*ore*",
putting 79 postings — Deloitte, TikTok, Yum! Brands — in *Mining / Materials*.
30% of the pool (242 of 809) carried the wrong industry.

**Layer 2 — negative contexts and signal specificity.** A signal that is a
real word can still appear in an unrelated phrase or a keyword list:

* "apply data mining, statistical analysis" -> not Mining / Materials
* "benefits such as bank partnerships"      -> not Financial Services
* "reimbursement to help offset internet costs" -> Allstate is not Technology
* "Campus Data Engineer Intern" at a hedge fund -> not Education
* "hr, recruiter, consulting, assembly, saas, golang" -> a skills list, not a sector
* "Goodwill Industries International"       -> a charity, not Manufacturing
* "Olympic Medical Center"                  -> a hospital, not a device maker

Where the evidence was insufficient the audit left the job **UNKNOWN** rather
than assign an industry it could not support.
"""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import industries  # noqa: E402
from config.settings import Config  # noqa: E402
from services.industry import classify_industry, signal_present  # noqa: E402
from services.text_utils import word_present  # noqa: E402


def industry_of(title='Data Engineer', description='', company=''):
    return classify_industry(title=title, description=description,
                             company=company)['industry']


# ---------------------------------------------------------------------------
# Layer 1 — word boundaries
# ---------------------------------------------------------------------------
class SubstringBoundaryTests(unittest.TestCase):
    """The exact substrings that mislabelled 30% of the pool."""

    #: (configured signal, text containing it only as a substring)
    CASES = [
        ('ore', 'we need more core competency before storage'),
        ('ore', 'the score improved therefore we shipped'),
        ('oem', 'she wrote a poem for the team'),
        ('assay', 'he wrote a passable essay'),
        ('bank', 'we embankment the riverside'),
        ('mining', 'the examining committee met'),
    ]

    def test_signals_do_not_match_inside_other_words(self):
        for sig, text in self.CASES:
            with self.subTest(signal=sig, text=text[:32]):
                self.assertFalse(signal_present(sig, text),
                                 f'{sig!r} must not match {text!r}')

    def test_every_case_uses_a_real_configured_signal(self):
        """A boundary test on a word that is not a signal proves nothing."""
        configured = {s for sigs in industries.SIGNALS.values() for s in sigs}
        for sig, _text in self.CASES:
            with self.subTest(signal=sig):
                self.assertIn(sig, configured)

    def test_generic_words_are_not_signals_at_all(self):
        """The strongest protection is not configuring the word.

        These were signals in the pre-V3 taxonomy and are exactly the kind of
        word that appears incidentally in any posting.
        """
        configured = {s for sigs in industries.SIGNALS.values() for s in sigs}
        for word in ('plant', 'grid', 'network', 'agency', 'production ',
                     'internet', 'saas', 'campus', 'payments', 'care ',
                     'power '):
            with self.subTest(word=word):
                self.assertNotIn(word, configured)

    def test_the_mining_regression_directly(self):
        """79 postings landed in Mining / Materials via "more"/"core"."""
        for company, description in (
            ('Deloitte', 'we need more core skills before the store opens'),
            ('TikTok', 'core platform work, more than 100 engineers'),
            ('Yum! Brands', 'store operations before the core release'),
        ):
            with self.subTest(company=company):
                self.assertNotEqual(
                    industry_of(description=description, company=company),
                    'MINERALS')

    def test_genuine_mining_evidence_still_classifies(self):
        self.assertEqual(
            industry_of(description='open-pit mining and ore extraction '
                                    'operations at the quarry'),
            'MINERALS')


# ---------------------------------------------------------------------------
# Layer 2 — negative contexts
# ---------------------------------------------------------------------------
class NegativeContextTests(unittest.TestCase):
    def test_data_mining_is_not_the_mining_industry(self):
        self.assertFalse(signal_present(
            'mining', 'apply data mining, statistical analysis and machine learning'))

    def test_other_mining_idioms_are_excluded(self):
        for phrase in ('text mining', 'process mining', 'crypto mining',
                       'bitcoin mining'):
            with self.subTest(phrase=phrase):
                self.assertFalse(signal_present('mining', f'we do {phrase} here'))

    def test_real_mining_survives_the_negative_contexts(self):
        self.assertTrue(signal_present(
            'mining', 'data mining experience plus mining site operations'))

    def test_bank_in_a_benefits_list_is_not_banking(self):
        self.assertFalse(signal_present(
            'bank', 'benefits such as bank partnerships and employee discounts'))

    def test_real_banking_still_matches(self):
        self.assertTrue(signal_present(
            'bank', 'the bank processes retail deposits'))

    def test_every_negative_context_actually_contains_its_signal(self):
        """A negative phrase that does not contain the signal is dead config."""
        for sig, phrases in industries.NEGATIVE_CONTEXTS.items():
            for phrase in phrases:
                with self.subTest(signal=sig, phrase=phrase):
                    self.assertIn(sig.strip(), phrase)

    def test_every_negative_signal_is_a_configured_signal(self):
        configured = {s for sigs in industries.SIGNALS.values() for s in sigs}
        for sig in industries.NEGATIVE_CONTEXTS:
            with self.subTest(signal=sig):
                self.assertIn(sig, configured)

    def test_every_negative_company_keyword_is_configured(self):
        configured = {k for kws in industries.COMPANY_KEYWORDS.values()
                      for k in kws}
        for kw in industries.NEGATIVE_COMPANY_CONTEXTS:
            with self.subTest(keyword=kw):
                self.assertIn(kw, configured)


# ---------------------------------------------------------------------------
# Layer 2 — signal specificity
# ---------------------------------------------------------------------------
class WeakSignalRemovalTests(unittest.TestCase):
    """Generic words removed because they were not sector evidence."""

    def test_internet_is_no_longer_a_technology_signal(self):
        """It classified Allstate — an insurer — as Technology."""
        self.assertNotIn('internet', industries.SIGNALS['TECHNOLOGY'])

    def test_an_internet_reimbursement_does_not_imply_technology(self):
        result = industry_of(
            title='Entry Level Internal Auditor',
            description='a monthly connectivity reimbursement to help offset '
                        'internet costs when working from home',
            company='Allstate')
        self.assertNotEqual(result, 'TECHNOLOGY')

    def test_allstate_now_reaches_its_actual_industry(self):
        self.assertEqual(
            industry_of(title='Entry Level Internal Auditor',
                        description='claims processing and underwriting for '
                                    'our insurance customers',
                        company='Allstate'),
            'INSURANCE')

    def test_gdp_of_the_internet_boilerplate_is_not_evidence(self):
        self.assertNotEqual(
            industry_of(description='our mission is to increase the gdp of '
                                    'the internet'),
            'TECHNOLOGY')

    def test_bare_saas_is_not_a_technology_signal(self):
        """It matched skills lists, not employer descriptions."""
        self.assertNotIn('saas', industries.SIGNALS['TECHNOLOGY'])

    def test_saas_in_a_skills_list_is_not_evidence(self):
        self.assertNotEqual(
            industry_of(description='hr, recruiter, supervisor, consulting, '
                                    'assembly, saas, golang, coordinator'),
            'TECHNOLOGY')

    def test_saas_describing_the_employer_still_classifies(self):
        for phrase in ('our saas product is trusted by',
                       'datadog is a global saas business',
                       'selling saas subscriptions to enterprises'):
            with self.subTest(phrase=phrase):
                self.assertEqual(industry_of(description=phrase), 'TECHNOLOGY')

    def test_campus_is_no_longer_an_education_signal(self):
        """In new-grad postings it means campus *recruiting*."""
        self.assertNotIn('campus', industries.SIGNALS['EDUCATION'])

    def test_campus_in_a_title_does_not_imply_education(self):
        for company, title in (('Jump Trading', 'Campus Data Engineer Intern'),
                               ('Two Sigma', 'AI Research Scientist - Campus')):
            with self.subTest(company=company):
                self.assertNotEqual(
                    industry_of(title=title, description='quantitative research',
                                company=company),
                    'EDUCATION')

    def test_real_education_evidence_still_classifies(self):
        self.assertEqual(
            industry_of(description='supporting academic research and '
                                    'research computing for the university'),
            'EDUCATION')

    def test_bare_payments_is_not_a_finance_signal(self):
        self.assertNotIn('payments', industries.SIGNALS['FINANCE'])

    def test_payments_boilerplate_is_not_evidence(self):
        self.assertNotEqual(
            industry_of(description='from trust to payments, and from customer '
                                    'service to marketing we build products',
                        company='Airbnb'),
            'FINANCE')

    def test_a_payments_business_still_classifies(self):
        for phrase in ('our payment processing platform',
                       'we are a payments company',
                       'fintech and crypto experience'):
            with self.subTest(phrase=phrase):
                self.assertEqual(industry_of(description=phrase), 'FINANCE')


# ---------------------------------------------------------------------------
# Layer 2 — company-name keywords
# ---------------------------------------------------------------------------
class CompanyKeywordTests(unittest.TestCase):
    def test_a_hospital_is_not_a_medical_device_maker(self):
        self.assertEqual(
            industry_of(company='Olympic Medical Center',
                        description='reporting for hospital departments'),
            'HEALTHCARE')

    def test_medical_moved_off_the_device_keyword_list(self):
        self.assertNotIn('medical', industries.COMPANY_KEYWORDS['MEDICAL_DEVICES'])
        self.assertIn('medical', industries.COMPANY_KEYWORDS['HEALTHCARE'])

    def test_device_makers_still_classify(self):
        self.assertEqual(
            industry_of(company='Stryker',
                        description='implantable surgical instrument under '
                                    'iso 13485'),
            'MEDICAL_DEVICES')

    def test_goodwill_industries_is_not_manufacturing(self):
        self.assertNotEqual(
            industry_of(company='Goodwill Industries International',
                        description='support our donated goods programs'),
            'MANUFACTURING')

    def test_real_industrial_employers_still_classify(self):
        for company in ('Moses Lake Industries', 'Koch Industries'):
            with self.subTest(company=company):
                self.assertEqual(
                    industry_of(company=company, description='operations role'),
                    'MANUFACTURING')

    def test_healthcare_company_names_still_classify(self):
        for company in ('CVS Health', 'PAM Health', 'Universal Health Services'):
            with self.subTest(company=company):
                self.assertEqual(
                    industry_of(company=company, description='analytics role'),
                    'HEALTHCARE')


# ---------------------------------------------------------------------------
# The honesty rule
# ---------------------------------------------------------------------------
class PreferUnknownTests(unittest.TestCase):
    """§3 of the audit brief: UNKNOWN beats an unsupported industry."""

    def test_no_evidence_yields_unknown(self):
        self.assertEqual(
            industry_of(description='build data pipelines and dashboards',
                        company='Acme Corp'),
            'UNKNOWN')

    def test_unknown_carries_no_fabricated_evidence(self):
        result = classify_industry(title='Data Engineer',
                                   description='build pipelines',
                                   company='Acme')
        self.assertEqual(result['industry'], 'UNKNOWN')
        self.assertEqual(result['evidence'], [])
        self.assertIsNone(result['matched_phrase'])
        self.assertFalse(result['under_the_radar'])

    def test_a_classification_always_cites_its_evidence(self):
        result = classify_industry(
            title='Data Engineer',
            description='etl for our medical device manufacturing line under '
                        'iso 13485',
            company='Stryker')
        self.assertNotEqual(result['industry'], 'UNKNOWN')
        self.assertTrue(result['evidence'])
        self.assertTrue(result['matched_phrase'])

    def test_under_the_radar_is_never_a_competition_claim(self):
        result = classify_industry(
            title='Data Engineer',
            description='veterinary diagnostics for companion animals',
            company='IDEXX')
        blob = repr(result).lower()
        self.assertNotIn('low competition', blob)
        self.assertNotIn('less competitive', blob)


# ---------------------------------------------------------------------------
# Taxonomy still intact
# ---------------------------------------------------------------------------
class TaxonomyIntegrityTests(unittest.TestCase):
    def test_short_domain_acronyms_are_kept_and_still_match(self):
        """Short is not the same as unreliable — these are real jargon."""
        cases = {
            'plc': ('INDUSTRIAL_AUTOMATION', 'the plc and scada control the line'),
            'hl7': ('HEALTHCARE_TECHNOLOGY', 'we exchange hl7 messages'),
            'lims': ('LABORATORY_DIAGNOSTICS', 'the lims tracks each specimen'),
            'itar': ('DEFENSE', 'itar controlled program'),
            'reit': ('REAL_ESTATE', 'a reit portfolio of assets'),
            'iiot': ('INDUSTRIAL_TECHNOLOGY', 'iiot sensors on the equipment'),
            'ltl': ('LOGISTICS', 'ltl freight consolidation'),
        }
        for signal, (industry, text) in cases.items():
            with self.subTest(signal=signal):
                self.assertIn(signal, industries.SIGNALS[industry])
                self.assertTrue(signal_present(signal, text))

    def test_match_order_still_covers_every_industry_once(self):
        self.assertEqual(len(industries.MATCH_ORDER), len(industries.ALL))
        self.assertEqual(len(set(industries.MATCH_ORDER)), len(industries.ALL))

    def test_every_industry_still_has_signals_and_a_label(self):
        for key, cfg in industries.ALL.items():
            with self.subTest(industry=key):
                self.assertTrue(cfg['label'])
                self.assertTrue(cfg.get('signals'))

    def test_specific_sectors_still_beat_generic_ones(self):
        cases = [
            ('MEDICAL_DEVICES', 'implantable surgical instrument, iso 13485'),
            ('ANIMAL_HEALTH', 'veterinary diagnostics for companion animals'),
            ('UTILITIES', 'smart meter ami data and outage management'),
            ('RAIL', 'positive train control and rolling stock for freight rail'),
            ('PAPER_PULP', 'the pulp mill and papermaking operations'),
        ]
        for expected, description in cases:
            with self.subTest(industry=expected):
                self.assertEqual(industry_of(description=description), expected)

    def test_config_exposes_the_negative_context_tables(self):
        self.assertIs(Config.INDUSTRY_SIGNALS, industries.SIGNALS)
        self.assertTrue(industries.NEGATIVE_CONTEXTS)
        self.assertTrue(industries.NEGATIVE_COMPANY_CONTEXTS)

    def test_no_signal_is_a_bare_single_character(self):
        for industry, sigs in industries.SIGNALS.items():
            for sig in sigs:
                with self.subTest(industry=industry, signal=sig):
                    self.assertGreaterEqual(len(sig.strip()), 2)

    def test_classification_is_deterministic(self):
        args = dict(title='Data Engineer',
                    description='veterinary diagnostics for companion animals',
                    company='IDEXX')
        first = classify_industry(**args)['industry']
        for _ in range(5):
            self.assertEqual(classify_industry(**args)['industry'], first)


if __name__ == '__main__':
    unittest.main()
