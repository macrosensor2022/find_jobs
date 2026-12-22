import json
from datetime import datetime, timedelta, timezone
from typing import List, Dict
import sys
import os
import logging
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

logger = logging.getLogger(__name__)

from scrapers.linkedin_scraper import LinkedInScraper
from scrapers.remoteok_scraper import RemoteOKScraper
from scrapers.themuse_scraper import TheMuseScraper
from scrapers.arbeitnow_scraper import ArbeitnowScraper
from scrapers.remotive_scraper import RemotiveScraper
from scrapers.ats_scraper import (AtsBoardScraper, GreenhouseScraper, LeverScraper, AshbyScraper,
                                  FAST_BOARDS_DONE, _title_relevant, _workday_known_urls)
from scrapers.adzuna_scraper import AdzunaScraper
from scrapers.jsearch_scraper import JSearchScraper
from scrapers.github_simplify_scraper import GithubNewGradScraper, GithubInternScraper
from scrapers.foorilla_scraper import FoorillaScraper
from scrapers.freehire_scraper import FreehireScraper
from scrapers.profile_matcher import ProfileMatcher
from scrapers.sponsorship_data import lookup_employer
from scrapers.location_utils import (
    canonicalize_location, in_target_states, persist_unparsed,
)
from scrapers.metro_opportunity import (
    lookup_opportunity_score, compute_competition_score, compute_rank_score,
)
from backend.models import Job, SearchLog, SearchRun, SourceRun

# NUWorks is disabled from the normal workflow (Selenium + Duo login). The
# module is imported lazily so a missing Selenium install cannot break scrapes.
try:
    from scrapers.nuworks_scraper import NUWorksScraper
except Exception:  # pragma: no cover - optional dependency
    NUWorksScraper = None
from services.dedupe import (
    build_dedupe_key, company_looks_like_host, is_undisclosed_company,
    normalize_url, prefer as prefer_source, requisition_key,
    identifiers_conflict, same_requisition,
)
from services.freshness import is_expired as freshness_is_expired
from services.ranking import apply_to_model, score_job
from services import source_health
from config.settings import Config
import re


#: ``date_posted_origin`` values that a third party relayed rather than the
#: employer stated. They may fill an unknown posting date but never replace a
#: known one with a newer value (see ``_merge_duplicate``).
RELAYED_DATE_ORIGINS = ('freehire_posted',)

# Keyword-search APIs whose results must pass the employer boards' title test
# (ats_scraper._title_relevant) before they are scored and stored.
TITLE_GATED_SOURCES = ('adzuna', 'jsearch')


def _normalize_title(title: str) -> str:
    t = (title or '').lower().strip()
    t = re.sub(r'[^a-z0-9\s]', ' ', t)
    return re.sub(r'\s+', ' ', t).strip()


class _SourceTally:
    """Counters for one source inside one run, filled batch by batch."""

    def __init__(self, source, started_at):
        self.source = source
        self.started_at = started_at
        self.total = self.matched = self.new = self.duplicates = 0
        self.missing_apply_url = 0
        self.rejected = {}
        self.match_scores = []
        self.errors = []
        self.fetch_seconds = 0.0          # waiting on the network
        self.process_seconds = 0.0        # filter / score / dedupe / store
        self.first_batch_seconds = None   # first stored batch, from source start
        self.log = None


class JobScraperManager:
    def __init__(self, db_session, min_match_score: int = 30, progress_callback=None):
        self.db_session = db_session
        self.min_match_score = min_match_score
        self.profile_matcher = ProfileMatcher()
        self.progress_callback = progress_callback
        
        # Working scrapers (no API key required)
        self.scrapers = {
            'linkedin': LinkedInScraper(),
            'remoteok': RemoteOKScraper(),
            'themuse': TheMuseScraper(),
            'arbeitnow': ArbeitnowScraper(),
            'remotive': RemotiveScraper(),
            'ats': AtsBoardScraper(),
            'greenhouse': GreenhouseScraper(),
            'lever': LeverScraper(),
            'ashby': AshbyScraper(),
            'adzuna': AdzunaScraper(),
            'jsearch': JSearchScraper(),
            'github_newgrad': GithubNewGradScraper(),
            'github_intern': GithubInternScraper(),
            'foorilla': FoorillaScraper(),
            'freehire': FreehireScraper(),
        }
        self._attach_quota_gates()
        self.nuworks_scraper = None
        self._watchlist_cache = None
        self._location_prefs_cache = None
        self._last_rejections = {}

    def init_nuworks(self, username: str = None, password: str = None):
        """Opt-in only. NUWorks is excluded from the normal workflow."""
        from config.settings import Config

        if not getattr(Config, 'NUWORKS_ENABLED', False):
            raise RuntimeError(
                'NUWorks is disabled. Set NUWORKS_ENABLED=true to enable it.'
            )
        if NUWorksScraper is None:
            raise RuntimeError('NUWorks scraper is unavailable in this build.')
        self.nuworks_scraper = NUWorksScraper(username, password)
        self.scrapers['nuworks'] = self.nuworks_scraper

    def _watchlist(self):
        """Target companies from the DB, falling back to the config seed."""
        if self._watchlist_cache is not None:
            return self._watchlist_cache
        from config.settings import Config

        entries = []
        try:
            from backend.models import WatchlistCompany
            rows = WatchlistCompany.query.filter_by(is_active=True).all()
            entries = [{'name': r.name, 'priority': r.priority} for r in rows]
        except Exception:
            entries = []
        if not entries:
            entries = [
                {'name': name, 'priority': 2}
                for name in getattr(Config, 'WATCHLIST_COMPANIES', [])
            ]
        self._watchlist_cache = entries
        return entries

    def _location_prefs(self):
        """User-editable location prefs from the DB, else config defaults."""
        if self._location_prefs_cache is not None:
            return self._location_prefs_cache
        prefs = None
        try:
            from backend.models import Preference
            row = Preference.query.filter_by(key='location_preferences').first()
            if row and isinstance(row.parsed, dict):
                prefs = row.parsed
        except Exception:
            prefs = None
        self._location_prefs_cache = prefs or {}
        return self._location_prefs_cache

    def _apply_location_prefs_to_scrapers(self):
        """Keep source-level location skips in sync with the UI prefs."""
        from config.settings import Config

        prefs = self._location_prefs()
        excluded = prefs.get('excluded_states') or getattr(Config, 'EXCLUDED_STATES', [])
        for name in ('github_newgrad', 'github_intern'):
            scraper = self.scrapers.get(name)
            if scraper is not None:
                scraper.excluded_states = list(excluded)

    def _filter_and_score(self, jobs: List[Dict], min_score: int) -> List[Dict]:
        """Score discovered jobs and keep the ones worth storing.

        The same engine that powers the UI decides acceptance, so a job's
        stored score always matches the reason it was kept. Quality is not a
        gate here — it only affects ranking — because a thin description at
        discovery time is not a reason to discard a real posting.
        """
        accepted = []
        # Every discarded listing is counted under a reason so the Scraper page
        # can explain a low accept rate instead of just showing a small number.
        rejected = {
            'malformed': 0, 'scoring_error': 0, 'ineligible': 0,
            'below_min_score': 0, 'too_old': 0, 'off_target_title': 0,
        }
        max_age_days = getattr(Config, 'SCRAPE_MAX_AGE_DAYS', 14)
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)

        for job_data in jobs:
            if not isinstance(job_data, dict) or not job_data.get('title'):
                rejected['malformed'] += 1
                continue
            # A keyword-search API matches words anywhere in the ad: Adzuna's
            # "Data Engineer" returned "Enterprise Sales System Engineer" and
            # a public-health post that mention data. These sources get the
            # same title test the employer boards apply before storing.
            if (job_data.get('source') in TITLE_GATED_SOURCES
                    and not _title_relevant(job_data.get('title'))):
                rejected['off_target_title'] += 1
                continue

            # Age is judged on the *source* posting date. A listing with no
            # known posting date is kept — unknown is not the same as old.
            posted = job_data.get('date_posted')
            if isinstance(posted, datetime):
                dp = posted if posted.tzinfo else posted.replace(tzinfo=timezone.utc)
                if dp < cutoff:
                    rejected['too_old'] += 1
                    continue

            try:
                result = score_job(
                    job_data,
                    watchlist=self._watchlist(),
                    location_prefs=self._location_prefs() or None,
                )
            except Exception:
                logger.exception('Scoring failed for %s', job_data.get('title'))
                rejected['scoring_error'] += 1
                continue
            match = result['match']
            job_data['match_score'] = result['candidate_match_score']
            job_data['final_score'] = result['final_score']
            job_data['exp_hard_drop'] = match['experience']['hard_drop']
            job_data['matched_skills'] = match['skills']['matched']
            if not match['eligible']:
                rejected['ineligible'] += 1
                continue
            if result['candidate_match_score'] >= min_score:
                accepted.append(job_data)
            else:
                rejected['below_min_score'] += 1

        accepted.sort(key=lambda j: j.get('final_score') or 0, reverse=True)
        self._last_rejections = rejected
        return accepted

    def _merge_duplicate(self, existing: Job, job_data: dict, new_source: str):
        """Fold a duplicate into the stored job, preferring official postings."""
        import json
        from datetime import datetime, timezone

        # ---- Phase 12 — dedup/repost provenance ----
        now = datetime.now(timezone.utc)
        if existing.first_seen is None:
            existing.first_seen = now
        existing.last_seen = now

        src_list = set()
        if existing.source_list:
            try:
                src_list = set(json.loads(existing.source_list) or [])
            except (ValueError, TypeError):
                src_list = set()
        # Seed with the job's own source. Rows stored before source_list
        # existed have it empty, so without this a job found by a second
        # source reports source_count=1 and looks single-sourced.
        if existing.source:
            src_list.add(existing.source.lower())
        src_list.add((new_source or '').lower())
        existing.source_list = json.dumps(sorted(s for s in src_list if s))
        existing.source_count = max(1, len(src_list))

        new_url = job_data.get('job_url') or job_data.get('application_url')
        if new_url:
            known = set()
            if existing.alt_source_urls:
                try:
                    known = set(json.loads(existing.alt_source_urls) or [])
                except (ValueError, TypeError):
                    known = set()
            if new_url != existing.job_url and new_url not in known:
                known.add(new_url)
                existing.alt_source_urls = json.dumps(sorted(known)[:10])

        # A company ATS posting beats an aggregator copy of the same job.
        employer_supersedes = prefer_source(existing.source, new_source)
        if employer_supersedes:
            existing.source = new_source
            if new_url:
                existing.job_url = new_url
                existing.source_url = job_data.get('source_url') or new_url
                existing.application_url = job_data.get('application_url') or new_url
                existing.application_url_status = (
                    job_data.get('application_url_status') or 'unverified'
                )
            if job_data.get('external_id'):
                existing.external_id = job_data['external_id']

        # Fill in facts we did not previously have. Never overwrite a known
        # value with an unknown one.
        if existing.date_posted is None and job_data.get('date_posted'):
            existing.date_posted = job_data['date_posted']
            existing.date_posted_origin = job_data.get('date_posted_origin') or 'feed'
        elif (job_data.get('date_posted') and existing.date_posted
              and existing.date_posted_origin in RELAYED_DATE_ORIGINS
              and job_data.get('date_posted_origin') not in RELAYED_DATE_ORIGINS
              and employer_supersedes):
            # A relay stored first (its board finished before the employer's
            # slow one did): the employer's own record decides, in either
            # direction (#38). A relayed date only ever fills a gap.
            existing.date_posted = job_data['date_posted']
            existing.date_posted_origin = job_data.get('date_posted_origin') or 'feed'
        elif (job_data.get('date_posted') and existing.date_posted
              and job_data.get('date_posted_origin') not in RELAYED_DATE_ORIGINS):
            # Prefer a newer known posting date when the feed has one. A date
            # a third party merely relays may fill a gap (above) but never
            # moves a known date newer: that is how a stale role would be
            # made to look freshly posted.
            incoming = job_data['date_posted']
            current = existing.date_posted
            if getattr(incoming, 'tzinfo', None) is None:
                from datetime import timezone as _tz
                incoming = incoming.replace(tzinfo=_tz.utc)
            if getattr(current, 'tzinfo', None) is None:
                from datetime import timezone as _tz
                current = current.replace(tzinfo=_tz.utc)
            if incoming > current:
                existing.date_posted = job_data['date_posted']
                existing.date_posted_origin = job_data.get('date_posted_origin') or 'feed'
                # The same role re-posted with a newer posting date is a repost.
                existing.possible_repost = True

        # The source's own update time, when it publishes one. Kept separate
        # from date_posted so an edited listing never reads as a new posting.
        if job_data.get('source_updated_at'):
            incoming_update = job_data['source_updated_at']
            if getattr(incoming_update, 'tzinfo', None) is None:
                incoming_update = incoming_update.replace(tzinfo=timezone.utc)
            current_update = existing.source_updated_at
            if current_update is not None and current_update.tzinfo is None:
                current_update = current_update.replace(tzinfo=timezone.utc)
            if current_update is None or incoming_update > current_update:
                existing.source_updated_at = job_data['source_updated_at']

        # Third-party discovery metadata (Freehire's first-recorded time and
        # the upstream board it relayed). Filled when missing, never moved:
        # it is evidence of when *they* saw it, not of a posting date.
        for field in ('source_first_seen_at', 'source_upstream', 'source_upstream_id'):
            if getattr(existing, field, None) is None and job_data.get(field):
                setattr(existing, field, job_data[field])

        # The employer's requisition number fills a gap only. A closing date
        # tracks the employer: a deadline that was extended (or newly set)
        # replaces the old one, because that is what the posting now says.
        if not getattr(existing, 'requisition_id', None) and job_data.get('requisition_id'):
            existing.requisition_id = job_data['requisition_id']
        if job_data.get('closing_date'):
            existing.closing_date = job_data['closing_date']

        # A hostname stored as the company is the relay not knowing it; a real
        # employer name from the same posting replaces it, never the reverse.
        incoming_company = (job_data.get('company') or '').strip()
        if (company_looks_like_host(getattr(existing, 'company', None)) and incoming_company
                and not company_looks_like_host(incoming_company)
                and not is_undisclosed_company(incoming_company)):
            existing.company = incoming_company
            existing.dedupe_key = build_dedupe_key(existing)

        if not existing.application_url and job_data.get('application_url'):
            existing.application_url = job_data['application_url']
            existing.application_url_status = (
                job_data.get('application_url_status') or 'unverified'
            )
        if len(existing.description or '') < len(job_data.get('description') or ''):
            existing.description = job_data['description']
            existing.description_partial = job_data.get('description_partial')
            # The body now comes from this source. Carrying the old label
            # would misattribute it — and a relayed preview must stay marked
            # as one, or it would be scored as a fully read posting.
            existing.description_source = job_data.get('description_source')
            existing.description_fetched_at = None

        # Rediscovery is recorded in `last_seen` ONLY.
        #
        # `date_scraped` / `first_seen` mark when we first discovered the job
        # and never move again. Bumping them here is what used to make a
        # 45-day-old posting resurface as "new today" and win the Today
        # ranking on its rediscovery bonus. Seeing a job again is evidence it
        # is still open — it is not evidence it was posted again.
        existing.last_seen = now
        if existing.date_scraped is None:
            existing.date_scraped = existing.first_seen or now
        try:
            from services.freshness import evaluate as evaluate_freshness, is_expired
            fresh = evaluate_freshness(existing.date_posted)
            existing.freshness_hours = fresh.get('hours')
            existing.freshness_bucket = fresh.get('bucket')
            existing.is_expired = bool(is_expired(existing.date_posted))
        except Exception:
            logger.debug('Freshness refresh failed for job %s', existing.id, exc_info=True)

    def _material_changes(self, existing: Job, job_data: dict, new_source: str, match_kind: str):
        """Detect and apply a material change to a stored requisition.

        Only an identifier match (employer requisition, source id, the same
        URL) from a source at least as authoritative as the stored one may
        rename the row or replace its text; a relay's re-titled copy or a
        fuzzy match never does. Returns the change dicts (empty when nothing
        material changed). The posting date is not compared: a new date alone
        is not a change and never makes the job a new find.
        """
        from services import changes as change_service
        from services.dedupe import source_rank

        if match_kind not in change_service.STRONG_MATCHES:
            return []
        if source_rank(new_source) < source_rank(existing.source):
            return []
        try:
            found, new_facts, full_text = change_service.detect(existing, job_data)
        except Exception:
            logger.exception('Change detection failed for job %s', existing.id)
            return []
        if not found:
            return []
        fields = {c['field'] for c in found}
        if 'title' in fields:
            existing.title = job_data['title'].strip()
            existing.dedupe_key = build_dedupe_key(existing)
        if 'location' in fields:
            existing.location = job_data['location'].strip()
        if full_text and fields - {'title', 'location'}:
            # The employer's current text is the posting now, even when it is
            # shorter than what we held ("longer wins" is for copies of the
            # same text, not for an edited requisition).
            existing.description = job_data['description']
            existing.description_partial = job_data.get('description_partial')
            existing.description_source = job_data.get('description_source')
            existing.description_fetched_at = None
        return found

    def _record_changes(self, changed, source):
        """Store change rows, rescore the changed jobs, flag conflicts and
        note the change on the application. Runs after the batch commit;
        never touches the application's status or notes."""
        from backend.models import (Application, ApplicationEvent, JobChange,
                                    Preference, WatchlistCompany)
        from services import changes as change_service
        from services.rescore import rescore_jobs

        try:
            jobs = Job.query.filter(Job.id.in_(list(changed))).all()
            rescore_jobs(self.db_session,
                         {'Job': Job, 'WatchlistCompany': WatchlistCompany,
                          'Preference': Preference}, jobs)
            for job in jobs:
                rows = change_service.record(self.db_session, JobChange, job,
                                             changed[job.id], source=source)
                conflict = change_service.conflict_for(job)
                for row in rows:
                    row.conflict = conflict
                if change_service.affects_application(job):
                    change_service.note_on_application(
                        self.db_session, Application, ApplicationEvent, job, rows)
                logger.info('CHANGE %s @ %s: %s%s', job.title, job.company,
                            ', '.join(r.field for r in rows),
                            f' — conflict: {conflict}' if conflict else '')
            self.changes_recorded = getattr(self, 'changes_recorded', 0) + sum(
                len(v) for v in changed.values())
            self.db_session.commit()
        except Exception:
            logger.exception('Recording material changes failed')
            self.db_session.rollback()

    _BOARD_URL = re.compile(
        r'(?:boards|job-boards)\.greenhouse\.io/(?:embed/job_app\?for=)?(?P<gh>[\w\-]+)'
        r'|jobs\.lever\.co/(?P<lv>[\w\-]+)|jobs\.ashbyhq\.com/(?P<ab>[\w\-.%]+)'
        r'|//(?P<wd>[\w\-]+)\.wd\d+\.myworkdayjobs\.com', re.I)

    def _board_rank(self, days=120):
        """``{board_key: n}`` — eligible target-role postings each employer
        board produced recently. The fan-out reads high-yield boards first so
        a qualifying posting, when one exists, is stored and checked early.
        """
        from services.shortlist import title_group

        cutoff = datetime.now(timezone.utc) - timedelta(days=days)
        rows = (Job.query.with_entities(Job.title, Job.job_url, Job.application_url,
                                        Job.application_recommendation)
                .filter(Job.first_seen >= cutoff).all())
        rank = {}
        for title, job_url, apply_url, recommendation in rows:
            if recommendation == 'SKIP' or title_group(title) is None:
                continue
            match = self._BOARD_URL.search(f'{job_url or ""} {apply_url or ""}')
            if not match:
                continue
            for group, platform in (('gh', 'greenhouse'), ('lv', 'lever'),
                                    ('ab', 'ashby'), ('wd', 'workday')):
                if match.group(group):
                    key = f'{platform}/{match.group(group).lower()}'
                    rank[key] = rank.get(key, 0) + 1
                    break
        return rank

    def _inrun_candidates(self, ids):
        """``[(job_id, url)]`` worth a link check now: jobs this run stored
        that the shortlist would place, best class first. A link checked
        recently is reused, never re-fetched."""
        from services.freshness import needs_reverification
        from services.shortlist import build_shortlist

        jobs = Job.query.filter(Job.id.in_(list(ids))).all()
        if not jobs:
            return []
        data = build_shortlist(Job, rows=jobs, size=max(1, len(jobs)))
        groups = data['groups']
        ordered = (groups['confirmed'] + groups['likely'] + groups['early_career']
                   + data['restricted_leads'] + data['other_roles'])
        by_id = {job.id: job for job in jobs}
        unchecked = [re.compile(p, re.I) for p in getattr(Config, 'UNCHECKED_LINK_PATTERNS', ())]
        out = []
        for item in ordered:
            job = by_id.get(item['id'])
            url = job and (job.application_url or job.job_url)
            if not url or any(p.search(url) for p in unchecked):
                # A relay redirect is never fetched; queuing it would only
                # spend the run's budget (measured: 25 of 40 slots).
                continue
            status = (job.application_url_status or 'unknown').lower()
            if status == 'dead':
                continue
            if status == 'verified' and not needs_reverification(job.last_verified_at):
                continue
            out.append((job.id, url))
        return out

    def _apply_inrun_check(self, job_id, result):
        """Write one link check, rescore the job (eligibility reads the link)
        and report whether it is now a verified shortlist match."""
        from backend.models import Preference, WatchlistCompany
        from services.rescore import rescore_jobs
        from services.shortlist import build_shortlist
        from services.verification import apply_verification

        job = self.db_session.get(Job, job_id)
        if job is None:
            return {}
        apply_verification(job, result)
        rescore_jobs(self.db_session, {'Job': Job, 'WatchlistCompany': WatchlistCompany,
                                       'Preference': Preference}, [job])
        self.db_session.commit()
        hit = {'verified': (job.application_url_status or '') == 'verified'}
        if hit['verified']:
            data = build_shortlist(Job, rows=[job])
            groups = data['groups']
            if any(e['id'] == job.id for name in ('confirmed', 'likely', 'early_career')
                   for e in groups[name]):
                hit['shortlist'] = f'{job.title} — {job.company}'
        return hit

    @staticmethod
    def _coverage(per_source):
        """Which sources this run actually covered, so a faster run can never
        hide that it read less."""
        failed = sorted(n for n, r in per_source.items()
                        if (r or {}).get('status') == source_health.STATUS_FAILED)
        timed_out = sorted(n for n, r in per_source.items()
                           if 'did not finish within' in ((r or {}).get('message') or ''))
        disabled = sorted(n for n, r in per_source.items()
                          if (r or {}).get('status') == source_health.STATUS_DISABLED)
        partial = sorted(n for n, r in per_source.items()
                         if (r or {}).get('status') == source_health.STATUS_SUCCESS
                         and (r or {}).get('message'))
        ran = [n for n in per_source if n not in disabled]
        return {
            'complete': not failed and not timed_out,
            'sources_ran': len(ran),
            'sources_ok': len([n for n in ran if n not in failed]),
            'failed': failed,
            'timed_out': timed_out,
            'disabled': disabled,
            'partial': partial,
        }

    def _job_matches_locations(self, job_data: dict, locations: List[str]) -> bool:
        """Return True when a job location matches any requested location."""
        if not locations:
            return True

        job_location = (job_data.get('location') or '').lower()
        if not job_location:
            return False

        normalized_location = job_location.replace('.', '').replace(',', ' ')
        compact_location = normalized_location.replace(' ', '')

        location_aliases = {
            'united states': ['united states', 'usa', 'u.s.', 'u.s.a', 'us'],
            'usa': ['united states', 'usa', 'u.s.', 'u.s.a', 'us'],
            'maine': ['maine', 'me', 'portland me', 'portland maine'],
            'new york': ['new york', 'ny', 'nyc'],
            'new jersey': ['new jersey', 'nj'],
            'texas': ['texas', 'tx'],
            'colorado': ['colorado', 'co'],
            'utah': ['utah', 'ut'],
            'nevada': ['nevada', 'nv'],
            'arizona': ['arizona', 'az'],
            'california': ['california', 'ca'],
            'massachusetts': ['massachusetts', 'ma'],
            'washington': ['washington', 'wa'],
            'illinois': ['illinois', 'il'],
            'michigan': ['michigan', 'mi'],
            'ohio': ['ohio', 'oh'],
            'florida': ['florida', 'fl'],
            'remote': ['remote', 'anywhere', 'worldwide', 'global', 'work from home', 'wfh'],
        }

        for location in locations:
            location_key = (location or '').strip().lower()
            if not location_key:
                continue

            aliases = location_aliases.get(location_key, [location_key])
            for alias in aliases:
                alias_norm = alias.lower().replace('.', '').strip()
                alias_compact = alias_norm.replace(' ', '')
                if alias_norm in normalized_location or alias_compact in compact_location:
                    return True

        return False

    def _job_exists(self, source: str, job_data: dict):
        """Find an existing job using stable IDs before fuzzy matching.

        Order: external_id+source → job_url (any source) → company+title+location
        (cross-source, normalized title) to collapse JSearch aggregator triplicates.
        """
        self._last_match_kind = 'fuzzy'
        external_id = (job_data.get('external_id') or '').strip()
        job_url = (job_data.get('job_url') or '').strip()
        title = (job_data.get('title') or '').strip()
        company = (job_data.get('company') or '').strip()
        location = (job_data.get('location') or '').strip()

        if external_id:
            existing = Job.query.filter_by(source=source, external_id=external_id).first()
            if existing:
                self._last_match_kind = 'external_id'
                return existing

        # The employer's own requisition id is the strongest cross-source
        # identity: a repost under a new tracking URL or a mirror keeps it.
        requisition = (job_data.get('requisition_id') or '').strip()
        if requisition:
            for candidate in Job.query.filter(
                Job.requisition_id == requisition,
            ).limit(25).all():
                if same_requisition(candidate, dict(job_data, source=job_data.get('source') or source)):
                    self._last_match_kind = 'requisition'
                    return candidate

        # Cross-source URL dedup (JSearch / Adzuna / ATS often share apply links)
        if job_url:
            existing = Job.query.filter_by(job_url=job_url).first()
            if existing:
                self._last_match_kind = 'url'
                return existing
            normalized = normalize_url(job_url)
            if normalized:
                for candidate in Job.query.filter(
                    Job.job_url.ilike(f'%{normalized.split("/")[-1]}%')
                ).limit(25).all():
                    if normalize_url(candidate.job_url) == normalized:
                        self._last_match_kind = 'url'
                        return candidate

        # Same ATS tenant + same requisition, whichever career site
        # (Workday, Oracle Cloud HCM). The tenant is the company identity here:
        # relays name the employer inconsistently, or not at all.
        req_key = requisition_key(
            job_data.get('application_url') or job_url)
        if req_key:
            _, tenant, requisition = req_key.split('|', 2)
            for candidate in Job.query.filter(
                Job.job_url.ilike(f'%{tenant}.%'),
                Job.job_url.ilike(f'%{requisition}%'),
            ).limit(25).all():
                if requisition_key(candidate.job_url) == req_key:
                    self._last_match_kind = 'ats_requisition'
                    return candidate

        # Identity key: same employer + same role + same place, any source.
        # Fuzzy identity only when no identifier says the two postings differ
        # (different requisition ids, different cohort years).
        key = build_dedupe_key(job_data)
        if key:
            for existing in Job.query.filter_by(dedupe_key=key).limit(25).all():
                if not identifiers_conflict(existing, job_data):
                    return existing

        # Company+title is only an identity when the company is a real name.
        # Sources that withhold the employer (Foorilla's public feed) share one
        # placeholder across every listing, so matching on it would fold
        # unrelated "Data Engineer" postings into a single row.
        if company and title and not is_undisclosed_company(company):
            norm = _normalize_title(title)
            candidates = Job.query.filter(
                Job.company.ilike(company),
            ).all()
            for c in candidates:
                if identifiers_conflict(c, job_data):
                    continue
                if _normalize_title(c.title or '') == norm:
                    # Same company + title; location soft-match
                    if not location or not c.location:
                        return c
                    if location.lower() in (c.location or '').lower() or \
                       (c.location or '').lower() in location.lower():
                        return c

        if is_undisclosed_company(company) and external_id:
            # Nothing left to match on that is actually an identity. The
            # source-specific id was checked first and did not hit, so this is
            # a new posting — not the same job as some other untitled-employer
            # row that happens to share a title and a city.
            return None

        existing = Job.query.filter_by(
            source=source,
            title=title,
            company=company,
            location=location,
        ).first()
        if existing and identifiers_conflict(existing, job_data):
            return None
        return existing
    
    @staticmethod
    def _filter_by_keywords(jobs: List[Dict], keywords: List[str]) -> List[Dict]:
        """Keep listings whose title or description mentions any keyword.

        Mirrors the per-keyword filtering the full-feed adapters used to do
        internally, so switching to a single fetch does not widen the result
        set. With no keywords, everything passes and the downstream scoring
        gate decides.
        """
        if not keywords:
            return jobs
        terms = [
            [w for w in (k or '').lower().split() if len(w) > 2]
            for k in keywords
        ]
        terms = [t for t in terms if t]
        if not terms:
            return jobs

        kept, seen = [], set()
        for job in jobs:
            if not isinstance(job, dict):
                continue
            # Tags matter: RemoteOK and Arbeitnow tag postings with the stack
            # ("etl", "sql") where the title says only "Engineer", and their
            # own keyword filters read tags too.
            tags = job.get('tags') or []
            if isinstance(tags, (list, tuple)):
                tags = ' '.join(str(t) for t in tags)
            haystack = (
                f"{job.get('title') or ''} {job.get('description') or ''} {tags}"
            ).lower()
            if not any(any(w in haystack for w in words) for words in terms):
                continue
            key = job.get('job_url') or (job.get('title'), job.get('company'))
            if key in seen:
                continue
            seen.add(key)
            kept.append(job)
        return kept

    @staticmethod
    def _empty_source_result(source, started_at, run_status, message=None, error=None):
        """A zero-result outcome that still says *why* it is zero."""
        completed_at = datetime.now(timezone.utc)
        return {
            'source': source,
            'status': run_status,
            'message': message,
            'total_found': 0,
            'matched_jobs': 0,
            'new_jobs': 0,
            'duplicates': 0,
            'rejected': 0,
            'rejected_breakdown': {},
            'missing_apply_url': 0,
            'avg_match': None,
            'started_at': started_at.isoformat(),
            'completed_at': completed_at.isoformat(),
            'duration_seconds': round((completed_at - started_at).total_seconds(), 1),
            'errors': [error] if error else [],
        }

    #: Sources whose adapter makes one budgeted fan-out pass (``scrape()``
    #: ignores keyword loops) and applies its own location policy.
    FAN_OUT_SOURCES = ('ats', 'greenhouse', 'lever', 'ashby', 'adzuna', 'jsearch',
                       'github_newgrad', 'github_intern', 'foorilla', 'freehire')
    #: Sources read over a JSON/HTTP API in one pass (everything but the
    #: keyword x location crawlers).
    API_SOURCES = ('remoteok', 'themuse', 'arbeitnow', 'usajobs', 'remotive') + FAN_OUT_SOURCES
    #: The employer's own boards. Sources ranked after them in ``scrape_all``
    #: relay postings those boards also return, so they are stored only once
    #: these have finished and the employer's row is the one a copy merges into.
    EMPLOYER_SOURCES = ('ats', 'greenhouse', 'lever', 'ashby')
    SOURCE_PRIORITY = [
        'foorilla',
        'github_newgrad', 'github_intern',
        'adzuna', 'jsearch', 'ats', 'greenhouse', 'lever', 'ashby',
        # After the employer ATSs, so a Freehire copy of a posting they
        # already returned merges into the employer's row, not vice versa.
        'freehire',
        'remoteok', 'themuse', 'remotive', 'arbeitnow', 'usajobs',
        'linkedin', 'nuworks',
    ]

    def _attach_quota_gates(self):
        """Give each metered adapter a gate on the shared quota store. The gate
        holds an Engine, so fetch threads can use it without an app context.
        With no app context there is no store, the gate stays None, and the
        adapter refuses to send (BaseScraper._before_request)."""
        from services import api_quota
        try:
            from backend.models import db
            engine = db.engine
        except Exception:
            engine = None
        for name, scraper in self.scrapers.items():
            if getattr(scraper, 'quota_provider', None) and engine is not None:
                scraper.quota = api_quota.QuotaGate(scraper.quota_provider, engine)

    def _apply_run_caps(self, trigger):
        """Per-run call caps for metered adapters: the configured MAX_*_CALLS,
        lowered to <P>_MANUAL_RUN_CALLS when a person started the run."""
        from services import api_quota
        for scraper in self.scrapers.values():
            provider = getattr(scraper, 'quota_provider', None)
            if provider:
                scraper.max_calls = api_quota.run_cap(provider, scraper.max_calls, trigger)

    def _gate_source(self, source, started_at):
        """The empty result for a source that cannot run, else None."""
        # A source that cannot run is reported as disabled with the reason.
        # Reporting it as "success, 0 jobs" would hide a missing API key behind
        # a result that looks legitimate.
        status = source_health.source_status(source)
        if not status['enabled']:
            logger.info('SOURCE SKIPPED %s — %s', source, status['reason'])
            return self._empty_source_result(
                source, started_at,
                run_status=source_health.STATUS_DISABLED,
                message=status['reason'],
            )
        if source not in self.scrapers:
            logger.error('SOURCE ERROR %s — no adapter registered', source)
            return self._empty_source_result(
                source, started_at,
                run_status=source_health.STATUS_FAILED,
                message=f'Unknown source: {source}',
                error=f'Unknown source: {source}',
            )
        return None

    def fetch_source_batches(self, source, keywords, locations):
        """Yield lists of job dicts for one API source: the network phase only.

        Touches no database state, so ``scrape_all`` can run it in a worker
        thread (the location preferences it reads are cached first). The
        fan-out ATS source yields one list per employer board as each board
        finishes; every other source yields one list.
        """
        scraper = self.scrapers[source]
        if source in self.FAN_OUT_SOURCES:
            if hasattr(scraper, 'iter_board_batches'):
                for label, jobs in scraper.iter_board_batches():
                    # The fast employer boards are done; the slow Workday
                    # tenants carry on under their own budget.
                    yield FAST_BOARDS_DONE if label == FAST_BOARDS_DONE else jobs
                return
            if hasattr(scraper, 'scrape'):
                yield scraper.scrape(keywords=keywords, locations=locations)
            else:
                yield scraper.search_jobs()
            # These adapters already applied the location policy themselves
            # (Foorilla's US gate is deliberately conservative; Freehire
            # requires its own US geography *and* no non-US evidence), so
            # re-filtering here would drop legitimate rows on a second,
            # coarser test.
            return
        if source in getattr(Config, 'FULL_FEED_SOURCES', []):
            # These boards ignore the keyword argument and return one full
            # feed; the keyword was only ever used to filter the response
            # afterwards. Looping over 12 keywords therefore re-downloaded the
            # same payload 12 times — for The Muse, 432 HTTP round-trips and
            # >10 minutes per run. Fetch once and filter locally instead.
            all_jobs = self._filter_by_keywords(scraper.search_jobs(), keywords)
        else:
            all_jobs = []
            for keyword in keywords:
                all_jobs.extend(scraper.search_jobs(keyword=keyword))
        yield [job for job in all_jobs if self._job_matches_locations(job, locations)]

    def _begin_source(self, source, keywords, started_at=None):
        tally = _SourceTally(source, started_at or datetime.now(timezone.utc))
        tally.log = SearchLog(
            source=source,
            keyword=','.join(keywords[:3]) if keywords else source,
            location='USA',
            status='in_progress'
        )
        self.db_session.add(tally.log)
        self.db_session.commit()
        return tally

    def _store_batch(self, tally, jobs, default_source=None, commit_every=10):
        """Filter, score, dedupe and store one batch; commit it.

        Each batch is committed on its own, so what one employer board
        returned is visible to the UI while the next is still downloading,
        and a later failure never rolls back work already stored.
        """
        started = time.perf_counter()
        source = default_source or tally.source
        changed, created = {}, []
        matched = self._filter_and_score(jobs, self.min_match_score)
        for reason, count in (self._last_rejections or {}).items():
            tally.rejected[reason] = tally.rejected.get(reason, 0) + count
        tally.total += len(jobs)
        tally.matched += len(matched)
        for job_data in matched:
            job_source = job_data.get('source') or source
            tally.match_scores.append(job_data.get('match_score') or 0)
            if not job_data.get('application_url') and not job_data.get('job_url'):
                tally.missing_apply_url += 1
            existing = self._job_exists(job_source, job_data)
            if not existing:
                job = self._create_job_from_data(job_data, job_source)
                try:
                    self._enrich_job_with_opt_data(job, job_data)
                except Exception as enrich_err:
                    logger.warning(
                        'Enrichment failed for %s @ %s: %s',
                        job.title, job.company, enrich_err,
                    )
                self.db_session.add(job)
                created.append(job)
                tally.new += 1
                # Release SQLite write lock often so the UI stays responsive
                if commit_every and tally.new % commit_every == 0:
                    self.db_session.commit()
            else:
                tally.duplicates += 1
                match_kind = getattr(self, '_last_match_kind', 'fuzzy')
                found = self._material_changes(existing, job_data, job_source, match_kind)
                self._merge_duplicate(existing, job_data, job_source)
                if found:
                    changed[existing.id] = found
        self.db_session.commit()
        # What this batch added (deduplicated: a merge is not new), and what
        # changed materially — the only rows the in-run link check spends on.
        self._last_new_ids = [job.id for job in created] + list(changed)
        if changed:
            self._record_changes(changed, source)
        tally.process_seconds += time.perf_counter() - started
        if matched and tally.first_batch_seconds is None:
            tally.first_batch_seconds = round(
                (datetime.now(timezone.utc) - tally.started_at).total_seconds(), 1)
        return len(matched)

    def _fail_source(self, tally, exc):
        if tally.log is not None:
            tally.log.status = 'failed'
            tally.log.error_message = str(exc)
            tally.log.completed_at = datetime.now(timezone.utc)
        tally.errors.append(str(exc))
        try:
            self.db_session.rollback()
        except Exception:
            pass

    def _close_source(self, tally):
        log = tally.log
        if log is not None and log.status != 'failed':
            log.jobs_found = tally.total
            log.status = 'success'
            log.completed_at = datetime.now(timezone.utc)
            # Surface call-budget usage in error_message field for ops visibility
            if tally.source in ('adzuna', 'jsearch'):
                used = getattr(self.scrapers[tally.source], 'calls_used', None)
                cap = getattr(self.scrapers[tally.source], 'max_calls', None)
                if used is not None:
                    log.error_message = f'calls_used={used}/{cap}'
                    logger.info(f'{tally.source}: calls_used={used}/{cap}')
        try:
            self.db_session.commit()
        except Exception as commit_err:
            logger.exception('Commit failed for %s: %s', tally.source, commit_err)
            try:
                self.db_session.rollback()
            except Exception:
                pass
            tally.errors.append(f'commit: {commit_err}')
        try:
            persist_unparsed(self.db_session)
        except Exception:
            pass

    def scrape_source(self, source: str, keywords: List[str], locations: List[str]) -> Dict:
        started_at = datetime.now(timezone.utc)
        gated = self._gate_source(source, started_at)
        if gated is not None:
            return gated

        # LinkedIn uses keyword × location iteration — cap locations to avoid
        # 150+ page crawls.
        if source == 'linkedin':
            locations = getattr(Config, 'LINKEDIN_LOCATIONS', locations[:5])

        if source in self.API_SOURCES:
            tally = self._begin_source(source, keywords, started_at)
            batches = self.fetch_source_batches(source, keywords, locations)
            try:
                while True:
                    waited = time.perf_counter()
                    batch = next(batches, None)
                    tally.fetch_seconds += time.perf_counter() - waited
                    if batch is None:
                        break
                    if batch is FAST_BOARDS_DONE:
                        continue
                    self._store_batch(tally, batch)
            except Exception as e:
                self._fail_source(tally, e)
            self._close_source(tally)
            return self._source_result(tally)
        return self._scrape_keyword_locations(source, keywords, locations, started_at)

    def _scrape_keyword_locations(self, source, keywords, locations, started_at):
        """Standard keyword + location iteration (LinkedIn, etc.)."""
        tally = _SourceTally(source, started_at)
        scraper = self.scrapers[source]
        # Cap LinkedIn keywords so a huge UI selection cannot hang the server forever
        scrape_keywords = keywords
        if source == 'linkedin' and len(keywords) > 6:
            scrape_keywords = keywords[:6]
            logger.info(
                'LinkedIn: capping keywords from %d to %d for this run',
                len(keywords), len(scrape_keywords),
            )

        total_pairs = max(1, len(scrape_keywords) * len(locations))
        pair_i = 0
        for keyword in scrape_keywords:
            for location in locations:
                pair_i += 1
                if self.progress_callback:
                    try:
                        self.progress_callback({
                            'current_source': source,
                            'message': (
                                f'{source}: {keyword} @ {location} '
                                f'({pair_i}/{total_pairs})'
                            ),
                            'pair': pair_i,
                            'pairs_total': total_pairs,
                        })
                    except Exception:
                        pass

                log = SearchLog(
                    source=source,
                    keyword=keyword,
                    location=location,
                    status='in_progress'
                )
                self.db_session.add(log)
                self.db_session.commit()

                try:
                    waited = time.perf_counter()
                    jobs = scraper.search_jobs(keyword, location)
                    tally.fetch_seconds += time.perf_counter() - waited
                    self._store_batch(tally, jobs, commit_every=0)
                    log.jobs_found = len(jobs)
                    log.status = 'success'
                    log.completed_at = datetime.now(timezone.utc)
                except Exception as e:
                    log.status = 'failed'
                    log.error_message = str(e)
                    log.completed_at = datetime.now(timezone.utc)
                    tally.errors.append(f"{keyword}@{location}: {str(e)}")
                    try:
                        self.db_session.rollback()
                    except Exception:
                        pass

                try:
                    self.db_session.commit()
                except Exception as commit_err:
                    logger.exception(
                        'Commit failed for %s %s@%s: %s',
                        source, keyword, location, commit_err,
                    )
                    try:
                        self.db_session.rollback()
                    except Exception:
                        pass
        return self._source_result(tally)

    def _source_result(self, tally):
        source = tally.source
        started_at = tally.started_at
        completed_at = datetime.now(timezone.utc)
        rejected = tally.rejected
        rejected_total = sum(rejected.values())
        errors = tally.errors
        total_jobs = tally.total

        # A fan-out source (ats) can partially fail: some employer boards are
        # reachable and others are dead slugs. That has to be reported even
        # when the run as a whole succeeded, otherwise a 404 board silently
        # contributes zero inside a `success`.
        board_message = None
        board_health = None
        scraper_obj = self.scrapers.get(source)
        if hasattr(scraper_obj, 'failure_message'):
            try:
                board_message = scraper_obj.failure_message()
            except Exception:
                board_message = None
        if hasattr(scraper_obj, 'health_summary'):
            try:
                board_health = scraper_obj.health_summary()
            except Exception:
                board_health = None

        if errors:
            run_status = source_health.STATUS_FAILED
            message = errors[0][:200]
        elif total_jobs == 0 and board_message:
            # Nothing stored *and* the adapter reports a failure (a 403 on
            # every page, a changed response format): failed, with why.
            run_status = source_health.STATUS_FAILED
            message = board_message
        elif total_jobs == 0:
            # Ran cleanly and the board genuinely had nothing for us. That is a
            # real answer, distinct from "disabled" and from "failed".
            run_status = source_health.STATUS_EMPTY
            message = board_message or 'Source returned no listings'
        else:
            run_status = source_health.STATUS_SUCCESS
            message = board_message

        duration = (completed_at - started_at).total_seconds()
        logger.info(
            'SOURCE COMPLETE %s status=%s discovered=%s accepted=%s new=%s '
            'duplicates=%s rejected=%s duration=%.1fs fetch=%.1fs process=%.1fs',
            source, run_status, total_jobs, tally.matched, tally.new,
            tally.duplicates, rejected_total, duration,
            tally.fetch_seconds, tally.process_seconds,
        )

        return {
            'source': source,
            'status': run_status,
            'message': message,
            'total_found': total_jobs,
            'matched_jobs': tally.matched,
            'new_jobs': tally.new,
            'duplicates': tally.duplicates,
            'rejected': rejected_total,
            'rejected_breakdown': dict(rejected),
            'missing_apply_url': tally.missing_apply_url,
            'avg_match': (
                round(sum(tally.match_scores) / len(tally.match_scores), 1)
                if tally.match_scores else None
            ),
            'started_at': started_at.isoformat(),
            'completed_at': completed_at.isoformat(),
            'duration_seconds': round(duration, 1),
            'fetch_seconds': round(tally.fetch_seconds, 1),
            'process_seconds': round(tally.process_seconds, 1),
            'first_batch_seconds': tally.first_batch_seconds,
            'errors': errors,
            'board_health': board_health,
        }

    def _create_job_from_data(self, job_data: dict, source: str) -> Job:
        """Create a Job model instance from job data dict.

        Timestamp contract, enforced here and nowhere else:

        * ``date_posted``  — the source's own posting date, or NULL. We never
          substitute discovery time; an unknown posting date stays unknown.
        * ``date_posted_origin`` — 'feed' when the source supplied the date,
          'unknown' when it did not.
        * ``date_scraped`` / ``first_seen`` — when *we* first saw the job. Set
          once, never moved.
        * ``last_seen`` — refreshed on every rediscovery (see
          ``_merge_duplicate``).
        """
        from services.maintenance import live_freshness

        discovered_at = datetime.now(timezone.utc)
        date_posted = job_data.get('date_posted')
        freshness_hours, freshness_bucket = live_freshness(date_posted, now=discovered_at)

        job_url = job_data.get('job_url')
        application_url = job_data.get('application_url')
        if application_url is None:
            application_url = job_url or None

        return Job(
            title=job_data.get('title'),
            company=job_data.get('company'),
            location=job_data.get('location'),
            description=job_data.get('description'),
            job_url=job_url,
            source=source,
            salary_min=job_data.get('salary_min'),
            salary_max=job_data.get('salary_max'),
            job_type=job_data.get('job_type', 'full-time'),
            date_posted=date_posted,
            is_remote=job_data.get('is_remote', False),
            external_id=job_data.get('external_id'),
            match_score=job_data.get('match_score', 0),
            freshness_hours=freshness_hours,
            freshness_bucket=freshness_bucket,
            market=job_data.get('market'),
            salary_predicted=job_data.get('salary_predicted'),
            description_partial=job_data.get('description_partial'),
            description_source=job_data.get('description_source'),
            source_url=job_data.get('source_url') or job_url or None,
            application_url=application_url,
            application_url_status=job_data.get('application_url_status') or (
                'unverified' if application_url else 'unknown'
            ),
            date_posted_origin=job_data.get('date_posted_origin') or (
                'feed' if date_posted else 'unknown'
            ),
            # Stored only when the source actually published one.
            source_updated_at=job_data.get('source_updated_at'),
            # A relaying source's own first-seen time and upstream board.
            # Discovery metadata only; never feeds freshness.
            source_first_seen_at=job_data.get('source_first_seen_at'),
            source_upstream=job_data.get('source_upstream'),
            source_upstream_id=job_data.get('source_upstream_id'),
            requisition_id=job_data.get('requisition_id'),
            closing_date=job_data.get('closing_date'),
            dedupe_key=build_dedupe_key(job_data),
            verification_status='unverified',
            date_scraped=discovered_at,
            first_seen=discovered_at,
            last_seen=discovered_at,
            source_count=1,
            source_list=json.dumps([(source or '').lower()] if source else []),
        )

    def _enrich_job_with_opt_data(self, job: Job, job_data: dict):
        """Add OPT intelligence + metro opportunity fields before saving.

        India (market=IN) skips sponsorship / LCA / metro — ranks on match + recency only.
        """
        from config.settings import Config

        market = (job_data.get('market') or job.market or 'US').upper()
        if market in ('IND', 'INDIA'):
            market = 'IN'
        job.market = market
        job.salary_predicted = job_data.get('salary_predicted')
        job.description_partial = job_data.get('description_partial')

        # Resolve the worksite before scoring so the location dimension can use
        # a real state instead of re-parsing the raw text.
        loc = canonicalize_location(job.location or '')
        job.worksite_city = loc.get('city')
        job.worksite_state = loc.get('state')
        job.metro = loc.get('metro')
        job.metro_code = loc.get('metro_code')

        # Age-based expiry, only when we actually know the posting date.
        job.is_expired = freshness_is_expired(job.date_posted)

        # Explainable scoring: seven weighted dimensions + opportunity +
        # quality, each stored with the evidence behind it.
        job.dedupe_key = job.dedupe_key or build_dedupe_key(job_data)
        scoring = score_job({
            'title': job.title,
            'company': job.company,
            'location': job.location,
            'description': job.description,
            'source': job.source,
            'date_posted': job.date_posted,
            'is_remote': job.is_remote,
            'worksite_state': loc.get('state'),
            'salary_min': job.salary_min,
            'salary_max': job.salary_max,
            'salary_predicted': job.salary_predicted,
            'description_partial': job.description_partial,
            # Who supplied the body. A relayed preview is held at REVIEW until
            # the employer's posting has been read (ranking.score_job).
            'description_source': job.description_source,
            'description_fetched_at': job.description_fetched_at,
            'application_url': job.application_url,
            'application_url_status': job.application_url_status,
            'verification_status': job.verification_status,
            'is_expired': job.is_expired,
            'duplicate_of_id': job.duplicate_of_id,
            'competition_score': job.competition_score,
            'sponsorship_hint': job_data.get('sponsorship_hint'),
            'source_list': job.source_list,
            'closing_date': job.closing_date,
        }, watchlist=self._watchlist(), location_prefs=self._location_prefs() or None)
        apply_to_model(job, scoring)

        # Hide only genuine disqualifiers (experience / role / authorization).
        # Excluded states are scored via location_blocked so the user can change
        # location prefs in the UI without jobs being permanently hard-hidden.
        if not scoring['match']['eligible']:
            job.is_hidden = True

        preferred = (
            (self._location_prefs() or {}).get('preferred_states')
            or getattr(Config, 'PREFERRED_STATES', None)
            or getattr(Config, 'TARGET_STATES', [])
        )
        job.in_target_states = in_target_states(
            loc.get('state'), preferred, allow_remote=True,
        )

        job.opt_field_related = (job.match_score or 0) >= Config.OPT_FIELD_MATCH_MIN

        if market == 'IN':
            # Skip US sponsorship / DOL-LCA / metro opportunity entirely
            job.is_everify = None
            job.h1b_lca_count = None
            job.wage_level = None
            job.employer_match_conf = None
            job.location_opportunity_score = None
            job.in_target_states = True  # do not hide India jobs via US state filter
            job.competition_score = compute_competition_score(
                {
                    'freshness_hours': job.freshness_hours,
                    'date_posted': job.date_posted,
                    'source': job.source,
                },
                source=job.source,
            )
            # Rank on match + recency only (no sponsor / location_opp penalty)
            job.opt_fit_score = job.match_score or 0
            job.rank_score = compute_rank_score(
                job.match_score,
                0.0,   # no sponsor confidence
                50.0,  # neutral location (not penalized for missing LCA)
                job.competition_score,
            )
            return

        # ---- US market: full OPT / metro pipeline ----
        emp = lookup_employer(job.company or '', self.db_session)
        job.is_everify = emp['is_everify']
        job.h1b_lca_count = emp['h1b_lca_count']
        job.wage_level = emp['wage_level']
        job.employer_match_conf = emp['employer_match_conf']

        job.opt_fit_score = ProfileMatcher.compute_opt_fit_score(
            job.match_score, job.is_everify,
            job.sponsorship_screen, job.opt_field_related,
        )

        opp = lookup_opportunity_score(self.db_session, job.metro_code)
        job.location_opportunity_score = opp
        job.competition_score = compute_competition_score(
            {
                'freshness_hours': job.freshness_hours,
                'date_posted': job.date_posted,
                'source': job.source,
            },
            source=job.source,
        )
        job.rank_score = compute_rank_score(
            job.match_score,
            job.employer_match_conf,
            job.location_opportunity_score,
            job.competition_score,
        )

        # ---- V3 — Industry intelligence + golden score ----------------------
        self._apply_v3_enrichment(job, job_data)

    def _apply_v3_enrichment(self, job: Job, job_data: dict):
        """Apply V3 industry + contact snapshot + golden enrichment.

        All values are evidence-derived; contact discovery is selective and only
        persists when a legitimate public contact was found. Re-scoring with the
        golden composite keeps the stored fields in lockstep.
        """
        import json

        # 1) Industry classification from the job's own text + company.
        from services.industry import classify_industry
        try:
            ind = classify_industry(
                title=job.title, description=job.description,
                company=job.company, source=job.source,
            )
            job.industry = ind['industry']
            job.industry_label = ind['label']
            job.under_the_radar = ind['under_the_radar']
            job.industry_evidence = json.dumps(ind['evidence'])
        except Exception:
            logger.debug('Industry classification failed for job %s', job.id, exc_info=True)

        # 2) Industry opportunity level + score for this industry (pool-based).
        self._refresh_industry_opportunity(job)

        # 3) Contact discovery (selective; never fabricates anything).
        from services.contact_intelligence import should_search_contacts, discover
        try:
            job_payload = self._job_as_dict(job)
            if should_search_contacts(job_payload):
                result = discover(job_payload)
                if result.get('status') == 'found' and result.get('contacts'):
                    best = result['contacts'][0]
                    job.recommended_contact_json = json.dumps(best)
        except Exception:
            logger.debug('Contact discovery failed for job %s', job.id, exc_info=True)

        # 4) Golden score recompute now that industry/contact context exists.
        self._refresh_golden(job)

    def _job_as_dict(self, job: Job) -> dict:
        return {
            'title': job.title, 'company': job.company,
            'location': job.location, 'description': job.description,
            'source': job.source,
            'industry_opportunity_score': job.industry_opportunity_score,
            'contact_relevance_score': (
                self._recommended_contact(job) or {}
            ).get('contact_relevance_score'),
            'competition_signal': job.competition_signal,
            'application_url_status': job.application_url_status,
            'application_priority_score': job.application_priority_score,
            'candidate_match_score': job.candidate_match_score,
            'role_family': job.role_family,
            'contact_hints': [],
        }

    def _recommended_contact(self, job: Job):
        import json as _json
        if not job.recommended_contact_json:
            return None
        try:
            return _json.loads(job.recommended_contact_json)
        except (ValueError, TypeError):
            return None

    def _refresh_industry_opportunity(self, job: Job):
        """Pull/refresh the industry opportunity level for the job's industry."""
        from services.industry import industry_opportunity
        from backend.models import Job as JobModel
        if not job.industry:
            return
        try:
            opp = industry_opportunity(self.db_session, JobModel, job.industry)
            job.industry_opportunity = opp['opportunity']
            job.industry_opportunity_score = opp['opportunity_score']
        except Exception:
            logger.debug('Industry opportunity refresh failed', exc_info=True)

    def _refresh_golden(self, job: Job):
        """Recompute the golden composite with post-scoring V3 context.

        Industry opportunity and contact relevance become known only after the
        initial scoring pass (which stored a neutral-baseline golden), so we
        recompute here so the persisted value reflects actually-discovered
        industry/contact signals. Contact never dominates — it carries a modest
        weight inside the composite.
        """
        from services.golden import golden_opportunity_score

        contact = self._recommended_contact(job) or {}
        fresh = (job.freshness_bucket or 'unknown')
        freshness_score = {'hot': 100.0, 'fresh': 85.0, 'recent': 65.0,
                           'aging': 45.0, 'old': 25.0, 'stale': 10.0,
                           'unknown': 50.0}.get(fresh, 50.0)
        result = golden_opportunity_score(
            match_score=job.candidate_match_score or 0,
            freshness_score=freshness_score,
            auth_status=job.sponsorship_status or 'unknown',
            quality_score=job.job_quality_score or 0,
            effort_estimate=job.application_effort_estimate,
            industry_opp_score=job.industry_opportunity_score,
            contact_relevance_score=contact.get('contact_relevance_score'),
            competition_signal=job.competition_signal,
        )
        job.golden_opportunity_score = result['score']

    def scrape_all(self, sources: List[str] = None, keywords: List[str] = None,
                   locations: List[str] = None, trigger: str = 'manual') -> Dict:
        """One discovery cycle over every requested source.

        Network fetches run concurrently, one worker thread per API source;
        everything that touches the database (filter, score, dedupe, store)
        stays on this thread, batch by batch, as results arrive. A run used to
        be strictly serial — 20-30 minutes with nothing from the employer
        boards stored until the last of them returned.

        Ordering that matters is kept: sources ranked after the employer ATSs
        (Freehire and the aggregators) are stored only once those have
        finished, so a relayed copy merges into the employer's row exactly as
        before. A source that is slow is given ``SOURCE_FETCH_DEADLINE_SECONDS``
        and then reported failed with what it had stored kept; it never holds
        up another source, and nothing already stored is removed.
        """
        import queue
        import threading
        from config.settings import Config

        if sources is None:
            sources = list(getattr(Config, 'DAILY_SOURCES', [
                'github_newgrad', 'adzuna', 'jsearch', 'ats', 'remoteok', 'themuse',
            ]))
        if keywords is None:
            keywords = Config.SEARCH_KEYWORDS[:5]
        if locations is None:
            locations = Config.TARGET_LOCATIONS

        # NUWorks never participates unless explicitly enabled.
        if not getattr(Config, 'NUWORKS_ENABLED', False):
            sources = [s for s in sources if s != 'nuworks']

        self._apply_location_prefs_to_scrapers()
        self._apply_run_caps(trigger)
        # Worker threads have no app context; read the cached prefs here.
        self._location_prefs()
        ats = self.scrapers.get('ats')
        if 'ats' in sources and hasattr(ats, 'prepare'):
            try:
                ats.prepare(known_urls=_workday_known_urls(), board_rank=self._board_rank())
            except Exception:
                logger.exception('Preparing the ATS fan-out failed; boards run unranked')

        priority = self.SOURCE_PRIORITY
        sources = sorted(
            sources,
            key=lambda s: priority.index(s) if s in priority else 50,
        )
        run_clock = time.perf_counter()

        results = {
            'started_at': datetime.now(timezone.utc).isoformat(),
            'sources': {},
            'total_new_jobs': 0,
            'total_matched_jobs': 0,
            'min_match_score': self.min_match_score,
            'first_result_seconds': None,
            'first_verified_seconds': None,
            'first_shortlist_seconds': None,
            'first_shortlist_job': None,
        }
        inrun = {'queued': 0, 'checked': 0, 'verified': 0, 'shortlist_matches': 0,
                 'pending': 0, 'queued_ids': set()}

        search_run = self._start_search_run(sources, keywords, trigger)
        if search_run is not None:
            results['search_run_id'] = search_run.id

        sources_done = []

        def progress(source, message, finished=False):
            if not self.progress_callback:
                return
            payload = {
                'current_source': source,
                'sources_done': list(sources_done),
                'sources_total': len(sources),
                'message': message,
                'total_new_jobs': results['total_new_jobs'],
                'total_matched_jobs': results['total_matched_jobs'],
                'links_verified_in_run': inrun['verified'],
                'shortlist_matches_in_run': inrun['shortlist_matches'],
                'first_shortlist_seconds': results['first_shortlist_seconds'],
                'failed_sources': sorted(
                    name for name, r in results['sources'].items()
                    if (r or {}).get('status') == source_health.STATUS_FAILED),
            }
            if finished:
                payload['partial_results'] = {
                    'sources': results['sources'],
                    'total_new_jobs': results['total_new_jobs'],
                    'total_matched_jobs': results['total_matched_jobs'],
                }
            try:
                self.progress_callback(payload)
            except Exception:
                pass

        def record(source, result):
            results['sources'][source] = result
            results['total_new_jobs'] += result.get('new_jobs', 0)
            results['total_matched_jobs'] += result.get('matched_jobs', 0)
            sources_done.append(source)
            self._record_source_run(search_run, source, result)
            progress(source, (
                f'Finished {source}: '
                f'{result.get("new_jobs", 0)} new / '
                f'{result.get("matched_jobs", 0)} matched'
            ), finished=True)

        def run_serially(source):
            progress(source, f'Scraping {source}…')
            if source == 'nuworks' and source not in self.scrapers:
                results['sources'][source] = {
                    'error': 'NUWorks is disabled in this configuration.',
                    'jobs_found': 0,
                    'disabled': True,
                }
                sources_done.append(source)
                return
            if source not in self.scrapers:
                results['sources'][source] = {
                    'error': f'Unknown source: {source}',
                    'jobs_found': 0
                }
                sources_done.append(source)
                return
            try:
                result = self.scrape_source(source, keywords, locations)
            except Exception as e:
                logger.exception('scrape_source(%s) crashed', source)
                result = {
                    'source': source,
                    'total_found': 0,
                    'matched_jobs': 0,
                    'new_jobs': 0,
                    'errors': [str(e)],
                    'error': str(e),
                }
                try:
                    self.db_session.rollback()
                except Exception:
                    pass
            record(source, result)

        # Sources that cannot run, or are not API sources, keep the serial
        # path: the gate answers instantly, and the keyword x location
        # crawlers (LinkedIn) run last, as before.
        concurrent = []
        for source in sources:
            if (source in self.scrapers and source in self.API_SOURCES
                    and self._gate_source(source, datetime.now(timezone.utc)) is None):
                concurrent.append(source)
        serial_early = [s for s in sources if s not in concurrent
                        and (s not in priority or priority.index(s) < priority.index('linkedin'))]
        serial_late = [s for s in sources if s not in concurrent and s not in serial_early]
        for source in serial_early:
            run_serially(source)

        employer_order = priority.index('ats')
        employer_pending = {s for s in concurrent if s in self.EMPLOYER_SOURCES}

        def is_relay(source):
            return (source not in self.EMPLOYER_SOURCES and source in priority
                    and priority.index(source) > employer_order)

        events = queue.Queue()

        def fetch_worker(source):
            last = time.perf_counter()
            try:
                for batch in self.fetch_source_batches(source, keywords, locations):
                    now = time.perf_counter()
                    if batch is FAST_BOARDS_DONE:
                        events.put(('milestone', source, None, now - last))
                    else:
                        events.put(('batch', source, batch, now - last))
                    last = now
                events.put(('done', source, None, time.perf_counter() - last))
            except Exception as exc:              # reported, never raised
                events.put(('error', source, exc, time.perf_counter() - last))

        deadline_seconds = float(getattr(Config, 'SOURCE_FETCH_DEADLINE_SECONDS', 900))
        tallies, held, ended, finished = {}, {}, {}, set()
        for source in concurrent:
            tallies[source] = self._begin_source(source, keywords)
            held[source] = []
            threading.Thread(target=fetch_worker, args=(source,), daemon=True,
                             name=f'fetch-{source}').start()
            progress(source, f'Scraping {source}…')
        deadline_at = time.perf_counter() + deadline_seconds

        # In-run link checks: a job stored by this run that the shortlist
        # would place is checked straight away, on a small pool, instead of
        # waiting for every source to finish. The network call runs in the
        # pool; the result is written here, on the storing thread.
        from concurrent.futures import ThreadPoolExecutor
        from services.verification import verify_url

        verify_budget = int(getattr(Config, 'VERIFY_INRUN_BUDGET', 40))
        verify_pool = ThreadPoolExecutor(
            max_workers=max(1, int(getattr(Config, 'VERIFY_CONCURRENCY', 6))),
            thread_name_prefix='verify-inrun')

        def verify_worker(job_id, url):
            try:
                result = verify_url(url)
            except Exception as exc:              # reported as unreachable
                result = {'url_status': 'unverified', 'verification_status': 'unreachable',
                          'http_status': None, 'detail': str(exc)[:200]}
            events.put(('verified', None, (job_id, result), 0.0))

        def queue_checks(ids):
            if not ids or inrun['queued'] >= verify_budget:
                return
            try:
                for job_id, url in self._inrun_candidates(ids):
                    if inrun['queued'] >= verify_budget:
                        break
                    if job_id in inrun['queued_ids']:
                        continue
                    inrun['queued_ids'].add(job_id)
                    inrun['queued'] += 1
                    inrun['pending'] += 1
                    verify_pool.submit(verify_worker, job_id, url)
            except Exception:
                logger.exception('Selecting in-run link checks failed')
                self.db_session.rollback()

        def checked(payload):
            job_id, result = payload
            inrun['pending'] -= 1
            inrun['checked'] += 1
            try:
                hit = self._apply_inrun_check(job_id, result)
            except Exception:
                logger.exception('Applying an in-run link check failed')
                self.db_session.rollback()
                return
            elapsed = round(time.perf_counter() - run_clock, 1)
            if hit.get('verified'):
                inrun['verified'] += 1
                if results['first_verified_seconds'] is None:
                    results['first_verified_seconds'] = elapsed
            if hit.get('shortlist'):
                inrun['shortlist_matches'] += 1
                if results['first_shortlist_seconds'] is None:
                    results['first_shortlist_seconds'] = elapsed
                    results['first_shortlist_job'] = hit['shortlist']
                    logger.info('FIRST SHORTLIST MATCH at %.1fs: %s', elapsed, hit['shortlist'])
                progress(None, f'Verified shortlist match: {hit["shortlist"]}')

        def store(source, batch):
            tally = tallies[source]
            try:
                stored = self._store_batch(tally, batch)
            except Exception as exc:
                logger.exception('Storing a %s batch failed', source)
                self._fail_source(tally, exc)
                return
            if stored and results['first_result_seconds'] is None:
                results['first_result_seconds'] = round(time.perf_counter() - run_clock, 1)
            queue_checks(getattr(self, '_last_new_ids', None))

        def finish(source, error=None):
            tally = tallies[source]
            if error is not None:
                self._fail_source(tally, error)
            self._close_source(tally)
            finished.add(source)
            employer_pending.discard(source)
            record(source, self._source_result(tally))

        def release_relays():
            if employer_pending:
                return
            for source in concurrent:
                if source in finished or not is_relay(source):
                    continue
                for batch in held[source]:
                    store(source, batch)
                held[source] = []
                if source in ended:
                    finish(source, ended[source])

        while len(finished) < len(concurrent):
            remaining = deadline_at - time.perf_counter()
            try:
                kind, source, payload, waited = events.get(timeout=max(0.05, remaining))
            except queue.Empty:
                kind = None
            if kind == 'verified':
                checked(payload)
                continue
            if kind is None:
                if time.perf_counter() < deadline_at:
                    continue
                # Deadline: whatever has not finished is reported failed; its
                # stored batches stay. Late events from its thread are ignored.
                for source in concurrent:
                    if source not in finished and source not in ended:
                        ended[source] = TimeoutError(
                            f'{source} did not finish within {deadline_seconds:.0f}s; '
                            f'{tallies[source].total} listings received before '
                            f'the deadline were kept')
                # `concurrent` is in priority order, so employer boards are
                # closed before the relays held behind them are stored.
                for source in concurrent:
                    if source in finished:
                        continue
                    for batch in held[source]:
                        store(source, batch)
                    held[source] = []
                    finish(source, ended[source])
                break
            if source in finished:
                continue
            tallies[source].fetch_seconds += waited
            if kind == 'milestone':
                # The fast employer boards are stored; relays held behind them
                # may go now. The slow tenants keep their own deadline and a
                # relay copy they later return still merges (#38).
                employer_pending.discard(source)
                release_relays()
                progress(source, f'{source}: fast employer boards done; slow tenants continuing')
                continue
            if kind == 'batch':
                if is_relay(source) and employer_pending:
                    held[source].append(payload)
                else:
                    store(source, payload)
                continue
            ended[source] = payload if kind == 'error' else None
            if not (is_relay(source) and employer_pending):
                finish(source, ended[source])
            release_relays()

        for source in serial_late:
            run_serially(source)
        results['source_order'] = list(sources_done)

        # Link checks still in flight get a short grace; anything left is
        # picked up by the post-run verifier, which skips fresh checks.
        grace_until = time.perf_counter() + float(getattr(Config, 'VERIFY_INRUN_GRACE_SECONDS', 20))
        while inrun['pending'] > 0 and time.perf_counter() < grace_until:
            try:
                kind, _, payload, _ = events.get(timeout=max(0.05, grace_until - time.perf_counter()))
            except queue.Empty:
                break
            if kind == 'verified':
                checked(payload)
        verify_pool.shutdown(wait=False, cancel_futures=True)
        results['inrun_verification'] = {k: v for k, v in inrun.items() if k != 'queued_ids'}
        results['coverage'] = self._coverage(results['sources'])

        # Every stored job just got a day older relative to the jobs we merged
        # in, so recompute the derived freshness columns for the whole table
        # rather than only for the rows this run touched.
        try:
            from services.lifecycle import refresh_lifecycle
            from services.maintenance import refresh_freshness
            results['freshness'] = refresh_freshness(self.db_session)
            results['lifecycle'] = refresh_lifecycle(self.db_session, Job)
        except Exception:
            logger.exception('Post-scrape freshness refresh failed')

        results['completed_at'] = datetime.now(timezone.utc).isoformat()
        results['duration_seconds'] = round(time.perf_counter() - run_clock, 1)
        self._finish_search_run(search_run, results)

        return results

    def _start_search_run(self, sources, keywords, trigger):
        """Open a SearchRun row so every run is auditable afterwards."""
        import json

        try:
            run = SearchRun(
                trigger=trigger or 'manual',
                status='running',
                sources=json.dumps(list(sources)),
                keywords=json.dumps(list(keywords or [])),
            )
            self.db_session.add(run)
            self.db_session.commit()
            return run
        except Exception:
            logger.warning('Could not open SearchRun row', exc_info=True)
            try:
                self.db_session.rollback()
            except Exception:
                pass
            return None

    def _record_source_run(self, search_run, source, result):
        try:
            status = result.get('status')
            if not status:
                status = (
                    source_health.STATUS_FAILED
                    if (result.get('errors') or result.get('error'))
                    else source_health.STATUS_SUCCESS
                )
            started_at = result.get('started_at')
            if isinstance(started_at, str):
                try:
                    started_at = datetime.fromisoformat(started_at)
                except ValueError:
                    started_at = None

            row = SourceRun(
                search_run_id=search_run.id if search_run is not None else None,
                source=source,
                status=status,
                jobs_discovered=result.get('total_found', 0),
                jobs_accepted=result.get('new_jobs', 0),
                jobs_matched=result.get('matched_jobs', 0),
                jobs_rejected=result.get('rejected', 0),
                rejected_breakdown=json.dumps(result.get('rejected_breakdown') or {}),
                duplicates=result.get('duplicates', 0),
                missing_apply_url=result.get('missing_apply_url', 0),
                avg_match=result.get('avg_match'),
                duration_seconds=result.get('duration_seconds'),
                fetch_seconds=result.get('fetch_seconds'),
                process_seconds=result.get('process_seconds'),
                first_batch_seconds=result.get('first_batch_seconds'),
                message=result.get('message'),
                error_message='; '.join(result.get('errors') or [])[:2000] or None,
                started_at=started_at or datetime.now(timezone.utc),
                completed_at=datetime.now(timezone.utc),
            )
            self.db_session.add(row)
            self.db_session.commit()
        except Exception:
            logger.warning('Could not record SourceRun for %s', source, exc_info=True)
            try:
                self.db_session.rollback()
            except Exception:
                pass

    def _finish_search_run(self, search_run, results):
        if search_run is None:
            return
        from config.settings import Config

        try:
            per_source = results.get('sources') or {}
            errors = [
                f'{name}: {"; ".join(data.get("errors") or [])}'
                for name, data in per_source.items()
                if data.get('errors') or data.get('error')
            ]
            discovered = sum(d.get('total_found', 0) for d in per_source.values())
            duplicates = sum(d.get('duplicates', 0) for d in per_source.values())
            matched = sum(d.get('matched_jobs', 0) for d in per_source.values())
            rejected = sum(d.get('rejected', 0) for d in per_source.values())
            stale = sum(
                (d.get('rejected_breakdown') or {}).get('too_old', 0)
                for d in per_source.values()
            )
            disabled = sum(
                1 for d in per_source.values()
                if d.get('status') == source_health.STATUS_DISABLED
            )
            failed = sum(
                1 for d in per_source.values()
                if d.get('status') == source_health.STATUS_FAILED
            )
            averages = [
                d['avg_match'] for d in per_source.values()
                if d.get('avg_match') is not None
            ]

            strong = Job.query.filter(
                Job.candidate_match_score >= Config.STRONG_MATCH_MIN,
                Job.scored_at >= search_run.started_at,
            ).count()
            excellent = Job.query.filter(
                Job.candidate_match_score >= Config.EXCELLENT_MATCH_MIN,
                Job.scored_at >= search_run.started_at,
            ).count()

            search_run.status = 'completed'
            search_run.first_result_seconds = results.get('first_result_seconds')
            search_run.first_verified_seconds = results.get('first_verified_seconds')
            search_run.first_shortlist_seconds = results.get('first_shortlist_seconds')
            search_run.coverage_json = json.dumps(results.get('coverage') or {})
            search_run.jobs_discovered = discovered
            search_run.jobs_accepted = results.get('total_new_jobs', 0)
            search_run.jobs_matched = matched
            search_run.jobs_rejected = rejected
            search_run.jobs_stale = stale
            search_run.sources_disabled = disabled
            search_run.sources_failed = failed
            search_run.duplicates = duplicates
            search_run.avg_match = (
                round(sum(averages) / len(averages), 1) if averages else None
            )
            search_run.strong_matches = strong
            search_run.excellent_matches = excellent
            search_run.error_count = len(errors)
            search_run.error_summary = '\n'.join(errors)[:4000] or None
            search_run.completed_at = datetime.now(timezone.utc)
            self.db_session.commit()
        except Exception:
            logger.warning('Could not finalize SearchRun', exc_info=True)
            try:
                self.db_session.rollback()
            except Exception:
                pass

    def close(self):
        if self.nuworks_scraper:
            self.nuworks_scraper.close()


def run_scraper_cli():
    import argparse
    from flask import Flask
    from backend.models import db
    from config.settings import Config
    
    parser = argparse.ArgumentParser(description='Job Scraper CLI')
    parser.add_argument('--sources', nargs='+', default=['remoteok', 'themuse'],
                        help='Sources to scrape')
    parser.add_argument('--keywords', nargs='+', help='Search keywords')
    parser.add_argument('--locations', nargs='+', help='Locations to search')
    parser.add_argument('--min-match', type=int, default=30, help='Minimum match score (default: 30)')
    parser.add_argument('--nuworks', action='store_true', help='Include NUWorks (requires credentials)')
    
    args = parser.parse_args()
    
    app = Flask(__name__)
    app.config.from_object(Config)
    db.init_app(app)
    
    with app.app_context():
        db.create_all()
        
        manager = JobScraperManager(db.session, min_match_score=args.min_match)
        
        if args.nuworks:
            manager.init_nuworks()
            args.sources.append('nuworks')
        
        results = manager.scrape_all(
            sources=args.sources,
            keywords=args.keywords,
            locations=args.locations
        )
        
        print("\n=== Scraping Results ===")
        print(f"Started: {results['started_at']}")
        print(f"Completed: {results['completed_at']}")
        print(f"Minimum Match Score: {results['min_match_score']}%")
        print(f"Total New Jobs (40%+ match): {results['total_new_jobs']}")
        print("\nBy Source:")
        for source, data in results['sources'].items():
            if 'error' in data:
                print(f"  {source}: {data['error']}")
            else:
                print(f"  {source}: {data.get('new_jobs', 0)} new jobs, {data.get('matched_jobs', 0)} matched (errors: {len(data.get('errors', []))})")
        
        manager.close()


if __name__ == '__main__':
    run_scraper_cli()
