"""The eligibility gate: hard failures vs. unknowns, and what they do to bands.

Every fixture quotes a posting stored on 2026-10-09 (UAMS, LSEG, Mastercard,
Applied Materials, Axos) or a minimal sentence of the same shape. No network,
no real database.
"""

import os
import sys
import unittest
from datetime import date, datetime, timedelta, timezone

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services import eligibility  # noqa: E402
from services.priority import (  # noqa: E402
    REC_APPLY_NOW, REC_HIGH_PRIORITY, REC_REVIEW, REC_SKIP, gate_recommendation,
    recommendation_for,
)
from services.ranking import score_job  # noqa: E402
from services.sponsorship import assess_sponsorship  # noqa: E402

GRAD = date(2027, 5, 15)
POSITIVE = (REC_APPLY_NOW, REC_HIGH_PRIORITY)

WORK = ('You will write SQL queries, build ETL pipelines in Python, model data '
        'in a warehouse, and maintain Power BI dashboards and data quality checks. ') * 4
READY_TEXT = ('This is a full-time position. Visa sponsorship is available. '
              'OPT candidates are welcome. We participate in E-Verify and will '
              'complete Form I-983 for STEM OPT. '
              'Open to candidates graduating in May 2027. ')


def _now():
    return datetime.now(timezone.utc)


def _job(description, **overrides):
    job = {
        'title': 'Data Engineer I', 'company': 'Example Co',
        'location': 'Boston, MA', 'description': WORK + description,
        'date_posted': _now() - timedelta(hours=6), 'source': 'greenhouse',
        'application_url': 'https://boards.greenhouse.io/example/jobs/1',
        'application_url_status': 'verified', 'last_verified_at': _now(),
        'source_count': 1,
    }
    job.update(overrides)
    return job


class SponsorshipStatementTests(unittest.TestCase):
    UAMS = ('Closing Date: 10/14/2026 Type of Position: Professional Staff - '
            'Project/Program Administration Job Type: Regular Work Shift: '
            'Sponsorship Available: No Institution Name: University of Arkansas')

    # User rule, 2026-10-27: a refusal that does not say how OPT is treated
    # is a question for the employer (post-completion OPT needs no employer
    # sponsorship), so it is YELLOW / needs review -- never a positive band,
    # never SKIP.
    def test_uams_sponsorship_available_no_needs_review(self):
        auth = assess_sponsorship('Business Intelligence Analyst', self.UAMS)
        self.assertEqual(auth['status'], 'yellow')
        self.assertEqual(auth['reason'], 'Employer states sponsorship is not available; '
                                         'how OPT is treated is not stated')
        self.assertIn('Sponsorship Available: No', auth['evidence'])
        self.assertEqual(auth['matched_text'], 'Sponsorship Available: No')

    def test_uams_can_never_reach_a_positive_band(self):
        result = score_job(_job(READY_TEXT + self.UAMS))
        self.assertEqual(result['application_recommendation'], REC_REVIEW)
        self.assertEqual(result['eligibility']['status'], eligibility.NEEDS_REVIEW)
        check = result['eligibility']['checks']['authorization']
        self.assertEqual(check['status'], eligibility.REVIEW)
        self.assertIn('"Sponsorship Available: No"', check['reason'])
        self.assertEqual(check['questions'], [eligibility.Q_OPT, eligibility.Q_SPONSOR])

    def test_bare_refusals_need_review(self):
        for text in ('We will not sponsor visas for this role.',
                     'Visa Sponsorship: No',
                     'No sponsorship is available for this position.',
                     'Candidates must be authorized to work without sponsorship.'):
            with self.subTest(text=text):
                self.assertEqual(assess_sponsorship('Analyst', text)['status'], 'yellow')

    def test_future_scoped_refusals_are_hard_failures(self):
        for text in ('There is no sponsorship now or in the future.',
                     'We will not sponsor now or in the future.',
                     'Must not require current or future visa sponsorship.',
                     'We do not offer future sponsorship for this role.'):
            with self.subTest(text=text):
                self.assertEqual(assess_sponsorship('Analyst', text)['status'], 'red')

    def test_citizenship_beats_an_earlier_soft_refusal(self):
        auth = assess_sponsorship('Analyst', 'Sponsorship Available: No. '
                                             'Candidate must be a U.S. citizen.')
        self.assertEqual(auth['status'], 'red')
        self.assertEqual(auth['reason'], 'US citizenship required')

    def test_unrestricted_authorization_needs_review(self):
        for text in ('Requires unrestricted work authorization in the US.',
                     'Must be authorized to work in the U.S. without restrictions.'):
            with self.subTest(text=text):
                self.assertEqual(assess_sponsorship('Analyst', text)['status'], 'yellow')

    def test_a_hard_failure_overrides_any_score(self):
        verdict = {'status': 'failed', 'failures': [
            {'check': 'authorization', 'reason': 'Employer states sponsorship is not available'}],
            'open_items': []}
        self.assertEqual(gate_recommendation(recommendation_for(99), verdict)['action'], REC_SKIP)


class AmbiguousAuthorizationTests(unittest.TestCase):
    LSEG = ('Ideal candidates will have the rights to work in the US without '
            'restrictions for the duration of the graduate programme.')

    def test_without_restrictions_needs_investigation_not_unclear_noise(self):
        check = eligibility.assess_authorization(assess_sponsorship('Analyst', self.LSEG))
        self.assertEqual(check['status'], eligibility.REVIEW)
        self.assertTrue(check['reason'].startswith('Needs investigation'))
        self.assertIn('without restrictions', check['evidence'])

    def test_ambiguous_wording_is_kept_out_of_apply_now(self):
        text = READY_TEXT.replace('Visa sponsorship is available. ', '') + self.LSEG
        result = score_job(_job(text))
        self.assertEqual(result['application_recommendation'], REC_REVIEW)
        self.assertEqual(result['eligibility']['status'], eligibility.NEEDS_REVIEW)

    def test_e_verify_is_not_sponsorship(self):
        auth = assess_sponsorship('AI Engineer', 'Axos participates in the U.S. E-Verify program.')
        self.assertEqual(auth['status'], 'unknown')
        self.assertTrue(auth['notes'])
        self.assertIn('not a statement about sponsorship', auth['notes'][0])
        self.assertEqual(eligibility.assess_authorization(auth)['status'], eligibility.UNKNOWN)

    def test_unstated_sponsorship_blocks_apply_now(self):
        text = READY_TEXT.replace('Visa sponsorship is available. ', '')
        result = score_job(_job(text))
        self.assertNotIn(result['application_recommendation'], POSITIVE)
        self.assertEqual(result['eligibility']['checks']['authorization']['status'], 'unknown')


class RefusalEvidenceTests(unittest.TestCase):
    """An explicit refusal fails, quoting the exact words that matched."""

    def _auth(self, text):
        return eligibility.assess_authorization(assess_sponsorship('Analyst', text))

    def test_bare_refusals_are_reviewed_with_the_exact_matched_text(self):
        cases = {
            'Job Type: Regular Sponsorship Available: No Institution Name: UAMS':
                'Sponsorship Available: No',
            'We will not sponsor visas for this role.': 'We will not sponsor',
        }
        for text, matched in cases.items():
            with self.subTest(text=text[:40]):
                check = self._auth(text)
                self.assertEqual(check['status'], eligibility.REVIEW)
                self.assertEqual(check['matched_text'], matched)
                self.assertIn(f'"{matched}"', check['reason'])

    def test_refusals_fail_with_the_exact_matched_text(self):
        cases = {
            'There is no sponsorship now or in the future for this role.':
                'no sponsorship now or in the future',
            'Candidates must be authorized to work without requiring sponsorship '
            'now or in the future.': 'without requiring sponsorship',
            'We are unable to support current or future work authorization.':
                'We are unable to support current or future work authorization',
            'Must be a U.S. citizen.': 'Must be a U.S. citizen',
        }
        for text, matched in cases.items():
            with self.subTest(text=text[:40]):
                check = self._auth(text)
                self.assertEqual(check['status'], eligibility.FAIL)
                self.assertEqual(check['matched_text'], matched)
                self.assertIn(f'"{matched}"', check['reason'])

    def test_refusal_reaches_the_card_summary(self):
        result = score_job(_job(READY_TEXT + 'We will not sponsor now or in the future.'))
        failure = result['eligibility']['failures'][0]
        self.assertEqual(failure['matched_text'], 'We will not sponsor')
        self.assertIn('"We will not sponsor"', result['recommendation']['reason'])

    def test_applicant_side_wording_is_not_a_refusal(self):
        check = self._auth('Applicants who do not provide work authorization documents '
                           'will be contacted.')
        self.assertNotEqual(check['status'], eligibility.FAIL)

    def test_positive_sponsorship_is_ok_with_its_evidence(self):
        for text in ('Sponsorship Available: Yes', 'Visa sponsorship is available.',
                     'We will sponsor H-1B visas for this role.'):
            with self.subTest(text=text):
                check = self._auth(text)
                self.assertEqual(check['status'], eligibility.OK)
                self.assertTrue(check['matched_text'])

    def test_unstated_sponsorship_is_review_not_approval_or_rejection(self):
        result = score_job(_job(READY_TEXT.replace('Visa sponsorship is available. ', '')))
        self.assertEqual(result['eligibility']['checks']['authorization']['status'],
                         eligibility.UNKNOWN)
        self.assertEqual(result['eligibility']['status'], eligibility.NEEDS_REVIEW)
        self.assertEqual(result['application_recommendation'], REC_REVIEW)

    def test_open_to_opt_is_not_a_sponsorship_promise(self):
        check = self._auth('Open to OPT candidates.')
        self.assertEqual(check['status'], eligibility.UNKNOWN)
        self.assertIn('sponsorship after OPT', check['reason'])


class StoredRefusalRegressionTests(unittest.TestCase):
    """Explicit refusals that were stored as `needs_review` on 2026-10-14.

    Each fell through to a YELLOW catch-all, or matched nothing, because the
    blocking pattern did not allow a qualifier ("provide *visa* sponsorship"),
    a comma-delimited aside, or a missing article ("MUST BE US Citizen").
    """

    # Hard failures under the 2026-10-27 rule: citizenship, or a refusal
    # scoped to the future. AssetMark / Pima County ("unable to provide visa
    # sponsorship") say nothing about OPT, so they are SOFT_CASES.
    SOFT_CASES = {
        'AssetMark': (
            'Candidates must be legally authorized to work in the US to be '
            'considered. We are unable to provide visa sponsorship for this position.',
            'unable to provide visa sponsorship', 'Employer states it will not sponsor'),
        'Pima County': (
            'The Information Technology Department is unable to provide visa '
            'sponsorship for this position.',
            'unable to provide visa sponsorship', 'Employer states it will not sponsor'),
    }
    CASES = {
        'Global Payments': (
            'Applicants must be authorized to work in the United States on a '
            'permanent basis; visa sponsorship, including future sponsorship for '
            'OPT holders, is not available for this position.',
            'visa sponsorship, including future sponsorship for OPT holders, is not available',
            'No sponsorship available'),
        'Highmark': (
            'JOB SUMMARY ***CANDIDATE MUST BE US Citizen (due to contractual/access '
            'requirements)*** About the Role',
            'MUST BE US Citizen', 'US citizenship required'),
    }

    def test_each_refusal_is_a_hard_failure_quoting_its_words(self):
        for employer, (text, matched, reason) in self.CASES.items():
            with self.subTest(employer=employer):
                auth = assess_sponsorship('Data Engineer I', text)
                self.assertEqual(auth['status'], 'red')
                self.assertEqual(auth['reason'], reason)
                self.assertEqual(auth['matched_text'], matched)
                check = eligibility.assess_authorization(auth)
                self.assertEqual(check['status'], eligibility.FAIL)
                self.assertIn(f'"{matched}"', check['reason'])

    def test_each_soft_refusal_is_reviewed_quoting_its_words(self):
        for employer, (text, matched, reason) in self.SOFT_CASES.items():
            with self.subTest(employer=employer):
                auth = assess_sponsorship('Data Engineer I', text)
                self.assertEqual(auth['status'], 'yellow')
                self.assertTrue(auth['reason'].startswith(reason))
                self.assertEqual(auth['matched_text'], matched)
                check = eligibility.assess_authorization(auth)
                self.assertEqual(check['status'], eligibility.REVIEW)
                self.assertIn(f'"{matched}"', check['reason'])
                result = score_job(_job(text))
                self.assertEqual(result['eligibility']['status'], eligibility.NEEDS_REVIEW)
                self.assertEqual(result['application_recommendation'], REC_REVIEW)

    def test_each_refusal_lands_in_skip_with_the_reason_on_the_card(self):
        for employer, (text, matched, _) in self.CASES.items():
            with self.subTest(employer=employer):
                result = score_job(_job(text))
                self.assertEqual(result['eligibility']['status'], eligibility.FAILED)
                self.assertEqual(result['application_recommendation'], REC_SKIP)
                failure = next(f for f in result['eligibility']['failures']
                               if f['check'] == 'authorization')
                self.assertEqual(failure['matched_text'], matched)
                self.assertIn(matched, failure['evidence'])
                self.assertIn(f'"{matched}"', result['recommendation']['reason'])

    def test_global_payments_also_fails_the_opt_check(self):
        text = self.CASES['Global Payments'][0]
        check = eligibility.assess_opt(text)
        self.assertEqual(check['status'], eligibility.FAIL)


class AmbiguousWordingStaysInReviewTests(unittest.TestCase):
    """Near-misses of the new patterns: none of them is a refusal."""

    AMBIGUOUS = (
        'Candidates must be legally authorized to work in the US.',
        'Applicants must be a U.S. citizen or authorized to work in the United States.',
        'You must be a US citizen, or otherwise authorized to work in the US.',
        'Sponsorship may be considered for exceptional candidates.',
        'Visa sponsorship, where applicable, is evaluated case by case.',
        'Some positions are eligible for visa sponsorship.',
    )

    def test_ambiguous_wording_needs_review_not_failure(self):
        for text in self.AMBIGUOUS:
            with self.subTest(text=text):
                auth = assess_sponsorship('Data Engineer I', text)
                self.assertEqual(auth['status'], 'yellow')
                self.assertEqual(eligibility.assess_authorization(auth)['status'],
                                 eligibility.REVIEW)
                result = score_job(_job(text))
                self.assertEqual(result['eligibility']['status'], eligibility.NEEDS_REVIEW)
                self.assertEqual(result['application_recommendation'], REC_REVIEW)

    def test_unable_to_provide_something_else_is_not_about_sponsorship(self):
        auth = assess_sponsorship('Data Engineer I', 'We are unable to provide relocation assistance.')
        self.assertEqual(auth['status'], 'unknown')

    def test_citizen_or_permanent_resident_is_still_a_requirement(self):
        auth = assess_sponsorship('Data Engineer I', 'Must be a U.S. citizen or permanent resident.')
        self.assertEqual(auth['status'], 'red')


class OptTests(unittest.TestCase):
    def test_opt_acceptance_is_ok(self):
        for text in ('Open to OPT candidates.', 'F-1 students are welcome to apply.',
                     'We accept candidates on OPT.'):
            with self.subTest(text=text):
                self.assertEqual(eligibility.assess_opt(text)['status'], eligibility.OK)

    def test_opt_refusal_fails_with_matched_text(self):
        for text, matched in (('We do not accept OPT or CPT candidates.', 'do not accept OPT'),
                              ('OPT/CPT candidates are not eligible for this role.',
                               'OPT/CPT candidates are not eligible')):
            with self.subTest(text=text):
                check = eligibility.assess_opt(text)
                self.assertEqual(check['status'], eligibility.FAIL)
                self.assertEqual(check['matched_text'], matched)

    def test_opt_listed_inside_a_sponsorship_refusal_fails(self):
        # Northern Trust / LabCorp wording.
        for text in ('No sponsorship is available for H-1B, L-1, F-1, J-1, OPT, CPT or any other visa.',
                     'Sponsorship (including H-1B, OPT/CPT, EAD) is not available.'):
            with self.subTest(text=text[:30]):
                check = eligibility.assess_opt(text)
                self.assertEqual(check['status'], eligibility.FAIL)
                self.assertTrue(check['matched_text'])

    def test_stem_opt_wording_is_not_a_regular_opt_answer(self):
        # A STEM OPT refusal is the stem_opt check's finding; it must not
        # read as accepting (or refusing) post-completion OPT.
        for text in ('We do not support STEM OPT extensions.',
                     'PNC will not provide sponsorship for employment visas or '
                     'participate in STEM OPT for this position.'):
            with self.subTest(text=text[:30]):
                self.assertEqual(eligibility.assess_opt(text)['status'], eligibility.UNKNOWN)

    def test_negated_acceptance_phrase_is_not_acceptance(self):
        check = eligibility.assess_opt('We are not able to support OPT at this time.')
        self.assertEqual(check['status'], eligibility.FAIL)
        self.assertEqual(check['matched_text'], 'not able to support OPT')

    def test_bare_opt_mention_needs_investigation(self):
        check = eligibility.assess_opt('Please indicate whether you are currently on OPT.')
        self.assertEqual(check['status'], eligibility.REVIEW)

    def test_unstated_or_verb_opt_is_unknown(self):
        for text in ('Nothing about visas here.', 'Users can opt in to emails; some opted out.'):
            with self.subTest(text=text):
                self.assertEqual(eligibility.assess_opt(text)['status'], eligibility.UNKNOWN)

    def test_opt_refusal_overrides_the_band(self):
        result = score_job(_job(READY_TEXT + 'We do not accept OPT candidates.'))
        self.assertEqual(result['application_recommendation'], REC_SKIP)
        self.assertEqual(result['eligibility']['failures'][0]['check'], 'opt')


class StemOptTests(unittest.TestCase):
    """STEM OPT = E-Verify + Form I-983, tracked apart from sponsorship.

    Each item says where its evidence came from; silence is unknown, never a
    refusal, and I-983 is never inferred from E-Verify.
    """

    def _stem(self, text, lookup=None):
        return eligibility.assess_stem_opt(text, assess_sponsorship('Analyst', text), lookup)

    # -- explicit refusal -> fail, exact words kept ------------------------
    def test_explicit_refusals_fail_with_exact_text(self):
        cases = {
            'We do not support STEM OPT extensions.': 'do not support STEM OPT',
            'The company will not complete Form I-983.': 'will not complete Form I-983',
            'We do not participate in E-Verify.': 'do not participate in E-Verify',
            'PNC will not provide sponsorship for employment visas or participate in '
            'STEM OPT for this position.': None,
            'The company does not sponsor/support H-1B petitions, TN, or Forms '
            'I-983/STEM OPT, for this role.': None,
        }
        for text, matched in cases.items():
            with self.subTest(text=text[:40]):
                check = self._stem(text)
                self.assertEqual(check['status'], eligibility.FAIL)
                self.assertTrue(check['matched_text'])
                if matched:
                    self.assertEqual(check['matched_text'], matched)
                self.assertIn(f'"{check["matched_text"]}"', check['reason'])
                self.assertEqual(check['source'], 'posting')

    def test_stem_refusal_sets_skip_and_shows_the_words(self):
        result = score_job(_job(READY_TEXT.replace(
            'We participate in E-Verify and will complete Form I-983 for STEM OPT. ', '')
            + 'We do not support STEM OPT extensions.'))
        self.assertEqual(result['application_recommendation'], REC_SKIP)
        failure = result['eligibility']['failures'][0]
        self.assertEqual(failure['check'], 'stem_opt')
        self.assertIn('"do not support STEM OPT"', result['recommendation']['reason'])

    # -- explicit support -> ok, with what it confirms ---------------------
    def test_explicit_support_is_recorded_with_what_it_confirms(self):
        check = self._stem('We support STEM OPT extensions for eligible graduates.')
        self.assertEqual(check['status'], eligibility.OK)
        self.assertEqual(check['matched_text'], 'support STEM OPT extensions')
        self.assertEqual(check['details']['confirms'], ['STEM OPT support'])
        self.assertIn('confirms: STEM OPT support', check['reason'])

    def test_support_plus_stated_details_lists_each(self):
        check = self._stem('We support STEM OPT extensions. We participate in E-Verify '
                           'and will complete Form I-983.')
        self.assertEqual(check['details']['confirms'],
                         ['STEM OPT support', 'E-Verify participation', 'Form I-983'])

    def test_e_verify_and_i983_both_stated_is_ok(self):
        check = self._stem('We are an E-Verify employer and will complete Form I-983 '
                           'for STEM OPT candidates.')
        self.assertEqual(check['status'], eligibility.OK)
        self.assertEqual(check['details']['e_verify']['source'], 'posting')
        self.assertEqual(check['details']['form_i983']['state'], 'confirmed')

    # -- E-Verify without I-983 -> unknown, I-983 not inferred --------------
    def test_e_verify_without_i983_leaves_i983_unknown(self):
        text = 'Axos participates in the U.S. E-Verify program.'
        self.assertEqual(eligibility.assess_authorization(
            assess_sponsorship('Analyst', text))['status'], eligibility.UNKNOWN)
        check = self._stem(text)
        self.assertEqual(check['status'], eligibility.UNKNOWN)
        self.assertEqual(check['details']['e_verify']['state'], 'confirmed')
        self.assertEqual(check['details']['e_verify']['evidence'], 'participates in the U.S. E-Verify')
        self.assertEqual(check['details']['form_i983']['state'], 'unknown')
        self.assertEqual(check['questions'], [eligibility.Q_I983])

    def test_naming_the_form_is_not_confirming_it(self):
        check = self._stem('We participate in E-Verify. Questions about Form I-983? Ask HR.')
        self.assertEqual(check['details']['form_i983']['state'], 'unknown')
        self.assertEqual(check['status'], eligibility.UNKNOWN)

    def test_e_verify_only_posting_stays_in_review(self):
        text = READY_TEXT.replace('Visa sponsorship is available. ', '').replace(
            ' and will complete Form I-983 for STEM OPT', '')
        result = score_job(_job(text))
        checks = result['eligibility']['checks']
        self.assertEqual(checks['authorization']['status'], eligibility.UNKNOWN)
        self.assertEqual(checks['stem_opt']['status'], eligibility.UNKNOWN)
        self.assertEqual(result['application_recommendation'], REC_REVIEW)

    # -- external lookup: provenance and reliability ------------------------
    def test_possible_name_match_is_labelled_verify(self):
        check = self._stem('Nothing about immigration.', {'listed': True})
        everify = check['details']['e_verify']
        self.assertEqual(everify['state'], 'possible')
        self.assertEqual(everify['source'], 'external_lookup')
        self.assertIn('Possible name match', everify['label'])
        self.assertIn('verify', everify['label'])
        self.assertEqual(check['status'], eligibility.UNKNOWN)
        self.assertIn(eligibility.Q_EVERIFY, check['questions'])

    def test_exact_lookup_match_confirms_e_verify_but_not_i983(self):
        check = self._stem('Nothing about immigration.', {'listed': True, 'match': 'exact'})
        everify = check['details']['e_verify']
        self.assertEqual(everify['state'], 'confirmed')
        self.assertEqual(everify['source'], 'external_lookup')
        self.assertIn('external lookup, not the posting', everify['label'])
        self.assertEqual(check['status'], eligibility.UNKNOWN)
        self.assertEqual(check['questions'], [eligibility.Q_I983])

    def test_stored_list_match_is_only_a_possible_match(self):
        # Job.is_everify does not record whether the name match was exact.
        result = score_job(_job(READY_TEXT.replace(
            'We participate in E-Verify and will complete Form I-983 for STEM OPT. ', ''),
            is_everify=True))
        everify = result['eligibility']['checks']['stem_opt']['details']['e_verify']
        self.assertEqual(everify['state'], 'possible')

    # -- nothing stated -> unknown + questions, never a refusal -------------
    def test_no_stem_opt_information_is_unknown_not_refusal(self):
        check = self._stem('Build ETL pipelines in Python and SQL.')
        self.assertEqual(check['status'], eligibility.UNKNOWN)
        self.assertIn('not a refusal', check['reason'])
        self.assertEqual(check['questions'], [eligibility.Q_EVERIFY, eligibility.Q_I983])

    def test_otherwise_eligible_job_without_stem_details_is_review_not_skip(self):
        result = score_job(_job(READY_TEXT.replace(
            'We participate in E-Verify and will complete Form I-983 for STEM OPT. ', '')))
        self.assertEqual(result['eligibility']['status'], eligibility.NEEDS_REVIEW)
        self.assertEqual(result['application_recommendation'], REC_REVIEW)
        self.assertEqual(result['eligibility']['failures'], [])
        items = {i['check']: i for i in result['eligibility']['open_items']}
        self.assertEqual(set(items), {'stem_opt'})
        self.assertEqual(items['stem_opt']['questions'], [eligibility.Q_EVERIFY, eligibility.Q_I983])


class TimingTests(unittest.TestCase):
    def test_start_date_before_graduation_is_a_hard_failure(self):
        text = ('MASTERCARD INTENDS TO FILL THIS POSITION BY 01/05/2027. If the fill '
                'date has passed, Mastercard intends to fill this position as soon as possible.')
        check = eligibility.assess_timing(text, GRAD)
        self.assertEqual(check['status'], eligibility.FAIL)
        self.assertIn('before your earliest June 2027 start', check['reason'])
        result = score_job(_job(READY_TEXT.replace('Open to candidates graduating in May 2027. ', '') + text))
        self.assertEqual(result['application_recommendation'], REC_SKIP)

    def test_a_date_elsewhere_in_the_text_is_not_a_start(self):
        # OneMain: benefits boilerplate, then an unrelated year.
        text = ('Paid sick leave, prorated based on start date. Paid holidays. '
                'Founded 2022.')
        self.assertNotEqual(eligibility.assess_timing(text, GRAD)['status'], eligibility.FAIL)

    def test_weekday_before_the_start_date_is_read(self):
        text = 'You must be available to start on Monday, January 25th, 2027.'
        self.assertEqual(eligibility.assess_timing(text, GRAD)['status'], eligibility.FAIL)

    def test_start_after_graduation_is_compatible(self):
        text = 'Programme start date: September 2027. Please make one application.'
        self.assertEqual(eligibility.assess_timing(text, GRAD)['status'], eligibility.OK)

    def test_graduation_window_including_may_2027(self):
        for text in ('Currently pursuing a degree, graduating in Spring 2027.',
                     'a final year Masters student who has completed all the requirements '
                     'of your course before summer 2027'):
            with self.subTest(text=text[:30]):
                self.assertEqual(eligibility.assess_timing(text, GRAD)['status'], eligibility.OK)

    def test_unknown_timing_is_not_application_ready(self):
        check = eligibility.assess_timing('Build data pipelines in Python.', GRAD)
        self.assertEqual(check['status'], eligibility.UNKNOWN)
        result = score_job(_job(READY_TEXT.replace('Open to candidates graduating in May 2027. ', '')))
        self.assertEqual(result['application_recommendation'], REC_REVIEW)

    def test_new_college_grad_label_alone_is_not_a_window(self):
        check = eligibility.assess_timing('Employee Type: New College Grad. Travel: Not Specified', GRAD)
        self.assertEqual(check['status'], eligibility.UNKNOWN)
        self.assertIn('Labelled new grad', check['reason'])

    def test_window_without_the_graduation_year_is_flagged(self):
        check = eligibility.assess_timing('Open to the Class of 2026.', GRAD)
        self.assertEqual(check['status'], eligibility.UNKNOWN)
        self.assertIn('2026', check['reason'])


class ExperienceTests(unittest.TestCase):
    def test_preferred_experience_is_not_a_barrier(self):
        # Applied Materials: one run-on sentence once the line breaks are gone.
        text = ('Minimum Qualifications: Bachelors degree in a related field '
                'Preferred Qualifications: 1-2 years of related experience '
                'Additional Information Time Type: Full time')
        result = score_job(_job(READY_TEXT + text))
        check = result['eligibility']['checks']['experience']
        self.assertEqual(check['status'], eligibility.OK)
        self.assertIn('preferred, not required', check['reason'])

    def test_required_experience_is_held_for_review_not_rejected(self):
        # A hard 2+ year minimum is screened out of the shortlist (user rule,
        # 2026-11-30) but held at review here: the band never drops to SKIP.
        result = score_job(_job(READY_TEXT + '2 years of experience in data analysis required.'))
        check = result['eligibility']['checks']['experience']
        self.assertEqual(check['status'], eligibility.REVIEW)
        self.assertIn('Hard 2+ year minimum', check['reason'])
        self.assertEqual(check['requirement_status'], 'excluded')
        self.assertNotEqual(result['application_recommendation'], REC_SKIP)
        self.assertNotIn(result['application_recommendation'], POSITIVE)

    def test_age_and_company_history_are_not_experience(self):
        from services.experience import analyze_experience
        for text in ('(Preferred) At least 18 years of age. Legally authorized to work.',
                     'With over 60 years of experience, AMA specializes in aerospace '
                     'engineering and analytics.'):
            with self.subTest(text=text[:30]):
                result = analyze_experience('Data Analyst', text)
                self.assertFalse(result['hard_drop'], result['reasons'])
                self.assertIsNone(result['required_years'])

    def test_years_with_a_domain_preference_are_still_required(self):
        # OpenAI: "preferably" qualifies the environment, not the years.
        from services.experience import analyze_experience
        result = analyze_experience('Analyst', 'Have 8+ years of experience in regulatory '
                                               'compliance, preferably in a global tech environment.')
        self.assertEqual(result['required_years'], 8.0)

    def test_required_range_is_not_understated(self):
        check = eligibility.assess_experience(
            {'required_years': 1.0, 'max_required_years': 3.0, 'evidence': ['x']})
        self.assertIn('1+ to 3+ years', check['reason'])

    def test_existing_hard_drop_still_fails(self):
        result = score_job(_job(READY_TEXT + 'Requires 6+ years of experience.'))
        self.assertEqual(result['eligibility']['checks']['experience']['status'], eligibility.FAIL)


class FullTimeAndLinkTests(unittest.TestCase):
    def test_full_time_must_be_stated(self):
        text = READY_TEXT.replace('This is a full-time position. ', '')
        result = score_job(_job(text))
        self.assertEqual(result['eligibility']['checks']['full_time']['status'], eligibility.UNKNOWN)
        self.assertNotIn(result['application_recommendation'], POSITIVE)

    def test_workday_schedule_field_states_full_time(self):
        check = eligibility.assess_full_time('SRE', 'Primary Location: Alpharetta. Schedule: Full time')
        self.assertEqual(check['status'], eligibility.OK)

    def test_benefits_boilerplate_is_not_full_time_evidence(self):
        check = eligibility.assess_full_time(
            'Analyst', 'We offer healthcare benefits for full time and part time positions.')
        self.assertEqual(check['status'], eligibility.UNKNOWN)

    def test_contract_title_is_a_hard_failure(self):
        for title in ('IT Analyst (Contract)', 'Data Services Analyst 2 - Labeling - Contract',
                      'Inside Sales Contractor'):
            with self.subTest(title=title):
                self.assertEqual(eligibility.assess_full_time(title, '')['status'],
                                 eligibility.FAIL)

    def test_contract_as_the_work_is_not_a_contract_role(self):
        for title in ('Contract Operations', 'Contract Manager'):
            with self.subTest(title=title):
                self.assertNotEqual(eligibility.assess_full_time(title, '')['status'],
                                    eligibility.FAIL)

    def test_job_board_link_is_not_an_employer_application(self):
        result = score_job(_job(READY_TEXT, application_url='https://foorilla.com/hiring/jobs/x-1/'))
        self.assertEqual(result['eligibility']['checks']['link']['status'], eligibility.REVIEW)

    def test_unverified_link_is_not_application_ready(self):
        result = score_job(_job(READY_TEXT, application_url_status='unverified'))
        self.assertEqual(result['eligibility']['checks']['link']['status'], eligibility.UNKNOWN)
        self.assertNotIn(result['application_recommendation'], POSITIVE)

    def test_everything_confirmed_is_ready(self):
        result = score_job(_job(READY_TEXT))
        self.assertEqual(result['eligibility']['status'], eligibility.READY,
                         result['eligibility']['open_items'])


class ApplyButtonTests(unittest.TestCase):
    """Job.to_dict: Apply needs a verified link AND a `ready` verdict."""

    @classmethod
    def setUpClass(cls):
        from backend.app import app
        cls.ctx = app.app_context()
        cls.ctx.push()

    @classmethod
    def tearDownClass(cls):
        cls.ctx.pop()

    def _model(self, description, **overrides):
        from backend.models import Job
        from services.ranking import apply_to_model
        data = _job(description, **overrides)
        job = Job(title=data['title'], company=data['company'], location=data['location'],
                  description=data['description'], source=data['source'],
                  application_url=data['application_url'],
                  application_url_status=data['application_url_status'],
                  date_posted=data['date_posted'], last_verified_at=data['last_verified_at'])
        apply_to_model(job, score_job(data))
        return job.to_dict()

    def test_ready_and_verified_enables_apply(self):
        self.assertTrue(self._model(READY_TEXT)['can_apply'])

    def test_verified_but_unknown_keeps_apply_disabled(self):
        data = self._model(READY_TEXT.replace('Visa sponsorship is available. ', ''))
        self.assertFalse(data['can_apply'])
        self.assertEqual(data['can_apply_label'], 'Review before applying')
        self.assertIn('Sponsorship is not stated', data['apply_status_detail'])
        self.assertIn('Ask the employer: ' + eligibility.Q_SPONSOR, data['apply_status_detail'])
        auth = next(i for i in data['eligibility']['open_items'] if i['check'] == 'authorization')
        self.assertEqual(auth['questions'], [eligibility.Q_SPONSOR])

    def test_hard_failure_says_not_eligible(self):
        data = self._model(READY_TEXT + 'Must be a U.S. citizen.')
        self.assertFalse(data['can_apply'])
        self.assertEqual(data['can_apply_label'], 'Not eligible')
        self.assertEqual(data['eligibility']['status'], 'failed')

    def test_row_scored_before_the_gate_keeps_apply_disabled(self):
        from backend.models import Job
        job = Job(title='x', application_url='https://example.com/a',
                  application_url_status='verified')
        self.assertFalse(job.to_dict()['can_apply'])


if __name__ == '__main__':
    unittest.main()
