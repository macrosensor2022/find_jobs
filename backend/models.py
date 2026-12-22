import json
from flask_sqlalchemy import SQLAlchemy
from datetime import datetime, timezone

db = SQLAlchemy()


def _utcnow():
    return datetime.now(timezone.utc)


def _iso(value):
    """Serialize a datetime as an unambiguous UTC ISO string.

    SQLite drops tzinfo, so everything read back is naive — and a naive
    ISO string like ``2026-09-07T17:30:00`` is parsed by
    ``new Date()`` as *local* time. On a UTC-5 machine that put every
    timestamp five hours in the future, so the UI reported every job and every
    search run as "Just now".

    Everything stored is UTC, so naive values get UTC attached before
    serializing and the browser converts to local time correctly.
    """
    if value is None:
        return None
    # Plain dates (grad_date, opt_start_date) carry no time and no zone —
    # serialize them as-is rather than inventing midnight UTC.
    if not isinstance(value, datetime):
        return value.isoformat()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _family_label(family):
    """Display name for a stored career family, or None.

    Kept out of `to_dict` so the import stays local — `backend.models` is
    imported by scripts that never touch the services layer.
    """
    if not family:
        return None
    from services.role_family import label_for
    return label_for(family)


def _load_json(raw, default):
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return default


# Apply is enabled only for a link we fetched and read. Every other state says
# plainly what we found; none of them claims the job is fake, and none of them
# quietly enables Apply.
_APPLY_LABELS = {
    'verified': 'Apply now',
    'dead': 'Posting closed',
    'blocked': 'Unable to verify — site blocked the check',
    'redirected': 'Unable to verify — link redirects',
    'unverified': 'Unable to verify',
    'unknown': 'Not checked yet',
}
_APPLY_DETAILS = {
    'verified': 'We loaded this page and found no closure notice.',
    'dead': 'The page returned "not found" or says the posting is closed.',
    'blocked': (
        'The site returned a login wall or rate limit, so we could not read '
        'the posting. It may still be open — open it yourself to check.'
    ),
    'redirected': (
        'The link redirected somewhere else, so we could not confirm the '
        'original posting. Open it yourself to check.'
    ),
    'unverified': 'We could not reach this page. It may still be open.',
    'unknown': 'This link has not been checked yet.',
}


def _apply_label(url, status):
    if not url:
        return 'No apply link'
    return _APPLY_LABELS.get((status or 'unknown').lower(), 'Unable to verify')


def _apply_detail(url, status):
    if not url:
        return 'No application URL was published by the source.'
    return _APPLY_DETAILS.get(
        (status or 'unknown').lower(), 'This link has not been checked yet.'
    )


def _gated_apply_label(url, status, eligibility):
    """The link label, unless the eligibility gate withholds Apply."""
    if url and (status or '').lower() == 'verified':
        verdict = (eligibility or {}).get('status')
        if verdict == 'failed':
            return 'Not eligible'
        if verdict != 'ready':
            return 'Review before applying'
    return _apply_label(url, status)


def _gated_apply_detail(url, status, eligibility):
    if url and (status or '').lower() == 'verified':
        verdict = (eligibility or {}).get('status')
        if verdict == 'failed':
            return '; '.join(f['reason'] for f in eligibility.get('failures') or [])
        if verdict == 'needs_review':
            items = eligibility.get('open_items') or []
            asks = [q for i in items for q in i.get('questions') or []]
            return ('Link verified. Check first: ' + '; '.join(i['reason'] for i in items)
                    + (' Ask the employer: ' + ' '.join(asks) if asks else ''))
        if verdict != 'ready':
            return 'Link verified, but this job has not been through the eligibility check yet.'
    return _apply_detail(url, status)


def _experience_requirement(job):
    from services.shortlist import experience_block, requirement_for
    return experience_block(requirement_for(job))


def _apply_link_summary(job):
    """The checked apply destination, for the card and the detail view."""
    from services.apply_link import summary
    return summary(job)


def _eligibility_summary(eligibility):
    if not eligibility:
        return {'status': None, 'failures': [], 'open_items': [],
                'work_authorization': {'state': None, 'label': None, 'reason': None, 'evidence': None},
                'start_fit': {'state': None, 'label': None, 'reason': None}}
    def brief(items):
        return [{'check': i.get('check'), 'reason': i.get('reason'),
                 'evidence': i.get('evidence'), 'matched_text': i.get('matched_text'),
                 'questions': i.get('questions') or [],
                 'details': i.get('details')} for i in items or []]
    from services.eligibility import start_fit_state, work_authorization_state
    return {'status': eligibility.get('status'),
            'failures': brief(eligibility.get('failures')),
            'open_items': brief(eligibility.get('open_items')),
            'work_authorization': work_authorization_state(eligibility),
            'start_fit': start_fit_state(eligibility)}


class Job(db.Model):
    __tablename__ = 'jobs'
    __table_args__ = (
        db.Index('idx_job_source', 'source'),
        db.Index('idx_job_status', 'application_status'),
        db.Index('idx_job_date_posted', 'date_posted'),
        db.Index('idx_job_is_hidden', 'is_hidden'),
        db.Index('idx_job_is_favorite', 'is_favorite'),
        db.Index('idx_job_is_applied', 'is_applied'),
        db.Index('idx_job_source_status', 'source', 'application_status'),
        db.Index('idx_job_final_score', 'final_score'),
        db.Index('idx_job_match', 'candidate_match_score'),
        db.Index('idx_job_dedupe_key', 'dedupe_key'),
        db.Index('idx_job_expired', 'is_expired'),
        db.Index('idx_job_company', 'company'),
        db.Index('idx_job_role_tier', 'role_tier'),
        db.Index('idx_job_sponsorship', 'sponsorship_status'),
        db.Index('idx_job_daily', 'is_expired', 'is_hidden', 'final_score'),
    )
    
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    company = db.Column(db.String(255), nullable=False)
    location = db.Column(db.String(255))
    description = db.Column(db.Text)
    job_url = db.Column(db.String(500))
    source = db.Column(db.String(50))  # linkedin, remoteok, themuse, etc.
    
    salary_min = db.Column(db.Integer)
    salary_max = db.Column(db.Integer)
    job_type = db.Column(db.String(50))  # full-time, internship, co-op
    
    date_posted = db.Column(db.DateTime)
    date_scraped = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    
    is_remote = db.Column(db.Boolean, default=False)
    is_favorite = db.Column(db.Boolean, default=False)
    is_applied = db.Column(db.Boolean, default=False)
    is_hidden = db.Column(db.Boolean, default=False)
    
    application_status = db.Column(db.String(50), default='not_applied')
    # Statuses: not_applied, applied, interviewing, offer, rejected, withdrawn
    
    notes = db.Column(db.Text)
    applied_date = db.Column(db.DateTime)
    
    external_id = db.Column(db.String(255))  # External job ID from source
    match_score = db.Column(db.Integer, default=0)  # Profile match score (0-100%)
    
    # OPT / sponsorship intelligence
    is_everify = db.Column(db.Boolean, nullable=True)
    opt_field_related = db.Column(db.Boolean, default=False)
    sponsorship_screen = db.Column(db.Boolean, default=False)
    h1b_lca_count = db.Column(db.Integer, nullable=True)
    wage_level = db.Column(db.Integer, nullable=True)
    employer_match_conf = db.Column(db.Float, nullable=True)
    freshness_hours = db.Column(db.Integer, nullable=True)
    opt_fit_score = db.Column(db.Integer, nullable=True)

    # Location / metro opportunity
    worksite_city = db.Column(db.String(255), nullable=True)
    worksite_state = db.Column(db.String(10), nullable=True)
    metro = db.Column(db.String(255), nullable=True)
    metro_code = db.Column(db.String(16), nullable=True)
    location_opportunity_score = db.Column(db.Float, nullable=True)
    competition_score = db.Column(db.Float, nullable=True)
    rank_score = db.Column(db.Float, nullable=True)
    in_target_states = db.Column(db.Boolean, nullable=True)
    required_years = db.Column(db.Float, nullable=True)
    exp_hard_drop = db.Column(db.Boolean, nullable=True)
    # Cheap SQL-filterable eligibility flags derived from the scoring engine.
    location_blocked = db.Column(db.Boolean, default=False)
    role_blocked = db.Column(db.Boolean, default=False)
    market = db.Column(db.String(8), nullable=True)  # US | IN
    salary_predicted = db.Column(db.Boolean, nullable=True)
    description_partial = db.Column(db.Boolean, nullable=True)

    # ---- Provenance: every claim must be traceable or explicitly unknown ----
    source_url = db.Column(db.String(500), nullable=True)      # listing page
    application_url = db.Column(db.String(500), nullable=True)  # real apply page
    application_url_status = db.Column(db.String(20), default='unknown')
    # unknown | unverified | verified | dead | blocked | redirected
    application_url_checked_at = db.Column(db.DateTime, nullable=True)
    date_posted_origin = db.Column(db.String(20), nullable=True)
    # feed | parsed_relative | unknown  — never fabricate a posting date
    # The source's own "last updated" timestamp, when it publishes one. A
    # separate fact from date_posted: editing a listing does not repost it.
    source_updated_at = db.Column(db.DateTime, nullable=True)
    # When a *relaying* source (Freehire) says it first recorded the listing,
    # and which upstream board it relayed it from. A third party's first-seen
    # time is discovery metadata, never a posting date (AGENTS.md #32).
    source_first_seen_at = db.Column(db.DateTime, nullable=True)
    source_upstream = db.Column(db.String(40), nullable=True)
    source_upstream_id = db.Column(db.String(255), nullable=True)
    # The employer's own requisition number and application deadline, only as
    # the employer's ATS publishes them (Greenhouse requisition_id /
    # application_deadline, Workday jobReqId / endDate). NULL means the source
    # did not say -- never derived from a URL or a title.
    requisition_id = db.Column(db.String(64), nullable=True)
    closing_date = db.Column(db.DateTime, nullable=True)
    last_verified_at = db.Column(db.DateTime, nullable=True)
    # The apply destination the "Apply on employer site" button opens, and the
    # proof it works (services/apply_link). Stricter than
    # application_url_status, which is a page-level check: verified here
    # means the employer's own record (or page) matched this employer and
    # requisition, was accepting applications and had an application path.
    # For a relayed listing it is the employer's posting found by requisition;
    # the relay link stays in application_url as the source listing.
    employer_apply_url = db.Column(db.String(500), nullable=True)
    apply_link_kind = db.Column(db.String(24), nullable=True)      # application_form | employer_posting
    apply_link_status = db.Column(db.String(20), nullable=True)    # NULL = not checked yet
    apply_link_checked_at = db.Column(db.DateTime, nullable=True)
    apply_link_verified_at = db.Column(db.DateTime, nullable=True)
    apply_link_detail = db.Column(db.Text, nullable=True)          # JSON: checks, detail, retry
    # What the employer's posting states about cohort, degree, graduation and
    # start windows, work arrangement and authorization wording, each with
    # its excerpt (services/posting_facts; JSON). Rebuilt on every score.
    posting_facts = db.Column(db.Text, nullable=True)
    # When a tracked fact (title, cohort, start window, location,
    # authorization wording) last changed. A posting-date change alone is
    # not material and never moves this (services/changes).
    last_material_change_at = db.Column(db.DateTime, nullable=True)
    verification_status = db.Column(db.String(20), default='unverified')
    # unverified | active | expired | unreachable
    is_expired = db.Column(db.Boolean, default=False)

    # ---- Deduplication ------------------------------------------------------
    dedupe_key = db.Column(db.String(255), nullable=True)
    duplicate_of_id = db.Column(db.Integer, nullable=True)
    alt_source_urls = db.Column(db.Text, nullable=True)  # JSON list
    # ---- Phase 12 — dedup / repost provenance -------------------------------
    first_seen = db.Column(db.DateTime, nullable=True)     # first discovery
    last_seen = db.Column(db.DateTime, nullable=True)       # most recent rediscovery
    source_count = db.Column(db.Integer, default=1)         # distinct sources seen
    source_list = db.Column(db.Text, nullable=True)         # JSON list of source names
    possible_repost = db.Column(db.Boolean, default=False)  # posting date advanced on merge

    # ---- Work authorization (evidence-backed, never inferred from employer) --
    sponsorship_status = db.Column(db.String(10), default='unknown')  # green|yellow|red|unknown
    sponsorship_evidence = db.Column(db.Text, nullable=True)
    sponsorship_evidence_source = db.Column(db.String(50), nullable=True)
    sponsorship_reason = db.Column(db.String(255), nullable=True)

    # ---- Role classification ------------------------------------------------
    role_family = db.Column(db.String(64), nullable=True)
    role_tier = db.Column(db.Integer, nullable=True)   # 1 | 2 | 3 | None
    seniority_level = db.Column(db.String(24), nullable=True)
    remote_type = db.Column(db.String(12), nullable=True)  # remote|hybrid|onsite|unknown

    # ---- V3 — Industry intelligence -----------------------------------------
    industry = db.Column(db.String(64), nullable=True)
    industry_label = db.Column(db.String(128), nullable=True)
    under_the_radar = db.Column(db.Boolean, default=False)
    industry_opportunity = db.Column(db.String(16), nullable=True)  # HIGH|MEDIUM|LOW|UNKNOWN
    industry_opportunity_score = db.Column(db.Float, nullable=True)
    industry_evidence = db.Column(db.Text, nullable=True)  # JSON list of evidence strings
    # ---- V3 — Golden opportunity (sibling to final_score, never overriding) ---
    golden_opportunity_score = db.Column(db.Float, nullable=True)
    # ---- V3 — Contact intelligence (best recommended contact snapshot) ------
    recommended_contact_json = db.Column(db.Text, nullable=True)  # JSON dict

    # ---- Completion (all explainable; breakdown stored as JSON) -------------
    candidate_match_score = db.Column(db.Integer, nullable=True)
    opportunity_score = db.Column(db.Integer, nullable=True)
    job_quality_score = db.Column(db.Integer, nullable=True)
    final_score = db.Column(db.Float, nullable=True)
    match_breakdown = db.Column(db.Text, nullable=True)   # JSON dimension->score
    match_reasons = db.Column(db.Text, nullable=True)     # JSON list of "why apply"
    match_gaps = db.Column(db.Text, nullable=True)        # JSON list of gaps
    match_risks = db.Column(db.Text, nullable=True)       # JSON list of risks
    opportunity_breakdown = db.Column(db.Text, nullable=True)
    quality_flags = db.Column(db.Text, nullable=True)
    freshness_bucket = db.Column(db.String(12), nullable=True)
    scored_at = db.Column(db.DateTime, nullable=True)

    # ---- Phase 2 / 5 / 9 / 10 — priority, competition, readiness, effort -----
    application_priority_score = db.Column(db.Integer, nullable=True)
    application_recommendation = db.Column(db.String(16), nullable=True)  # apply_now|apply|watch|skip
    application_readiness_score = db.Column(db.Integer, nullable=True)
    application_effort_estimate = db.Column(db.String(16), nullable=True)  # band string
    competition_signal = db.Column(db.String(16), nullable=True)   # LOW|MODERATE|HIGH|VERY_HIGH|UNKNOWN
    applicant_count = db.Column(db.Integer, nullable=True)
    applicant_count_source = db.Column(db.String(50), nullable=True)
    competition_captured_at = db.Column(db.DateTime, nullable=True)
    competition_breakdown = db.Column(db.Text, nullable=True)  # JSON
    readiness_breakdown = db.Column(db.Text, nullable=True)    # JSON
    skill_gap_matrix = db.Column(db.Text, nullable=True)       # JSON matrix
    hidden_fit = db.Column(db.Boolean, default=False)

    # ---- V2 §15 — scores kept separate from candidate match ---------------
    # Hidden Role: how strongly this is a role an obvious-title search would
    # have missed. Discovery: how hard the posting is to find at all.
    # Neither feeds final_score; both reach the ranking only through the
    # capped, fit-gated bonuses in services/priority.py.
    hidden_role_score = db.Column(db.Integer, nullable=True)
    hidden_role_reason = db.Column(db.Text, nullable=True)
    hidden_role_breakdown = db.Column(db.Text, nullable=True)   # JSON
    discovery_score = db.Column(db.Integer, nullable=True)
    discovery_breakdown = db.Column(db.Text, nullable=True)     # JSON
    # Component split behind application_priority_score, incl. whether the
    # hidden/discovery bonuses were gated off by a low candidate match.
    priority_breakdown = db.Column(db.Text, nullable=True)       # JSON
    # low | medium | high — how much of the match score was measurable.
    match_confidence = db.Column(db.String(8), nullable=True)
    # 0.0-1.0 share of the match weight that rested on observed evidence.
    # Selects the priority blend and gates the LOW PRIORITY / SKIP bands.
    match_measured_weight = db.Column(db.Float, nullable=True)

    # ---- Description enrichment provenance (Phase 6) ----------------------
    # Which ATS supplied the description text, and when we fetched it. `source`
    # still names who *discovered* the posting; this records who supplied the
    # body, so the two are never confused.
    # 'freehire_preview' marks a relayed, truncated preview: still to be read
    # from the employer's ATS (services/enrichment.is_relayed_preview).
    description_source = db.Column(db.String(32), nullable=True)
    description_fetched_at = db.Column(db.DateTime, nullable=True)

    # ---- Canonical lifecycle status (V2 §10) ------------------------------
    # ACTIVE | CLOSED | STALE | NEEDS_VERIFICATION. Derived from date_posted,
    # application_url_status and last_verified_at by services/lifecycle.py.
    # Like freshness_bucket this column exists for SQL filtering and goes
    # stale as wall-clock time passes — read paths use live_lifecycle_status().
    lifecycle_status = db.Column(db.String(20), nullable=True)

    is_not_interested = db.Column(db.Boolean, default=False)

    created_at = db.Column(db.DateTime, default=_utcnow)
    updated_at = db.Column(db.DateTime, default=_utcnow, onupdate=_utcnow)

    @property
    def apply_url(self):
        """The URL to send the user to, only when we actually have one."""
        return self.application_url or None

    def live_freshness(self, now=None):
        """Freshness recomputed against *now*, not against scoring time.

        The stored ``freshness_bucket``/``freshness_hours`` columns exist so
        the pipeline can filter in SQL, but they are only accurate as of the
        last refresh. Every read path uses this instead, so a job scored two
        weeks ago can never keep claiming it was posted yesterday.

        Derived from ``date_posted`` alone. Rediscovering a job does not make
        it newer, so scrape time is never substituted for a posting date.
        """
        from services.maintenance import live_freshness as _live
        return _live(self.date_posted, now=now)

    def eligibility(self):
        """The stored eligibility verdict (services/eligibility), or None."""
        import json
        try:
            detail = json.loads(self.priority_breakdown or '{}')
        except (TypeError, ValueError):
            return None
        verdict = detail.get('eligibility') if isinstance(detail, dict) else None
        return verdict if isinstance(verdict, dict) else None

    def live_lifecycle_status(self, now=None):
        """Lifecycle status recomputed against *now*.

        The stored ``lifecycle_status`` column is only accurate as of the last
        refresh: a job written as ACTIVE yesterday can be STALE today purely
        because time passed. Read paths use this so the dashboard can never
        claim a 40-day-old posting is active.
        """
        from services.lifecycle import evaluate
        return evaluate(self, now=now)

    def age_days(self, now=None):
        """Whole days since the source posted this job, or None if unknown."""
        hours, _ = self.live_freshness(now=now)
        return None if hours is None else hours // 24

    # Descriptions are the bulk of a job row. In a list of 200 they added up
    # to megabytes the browser never rendered — the detail modal re-fetches
    # the single job anyway. `summary=True` sends a preview instead.
    LIST_DESCRIPTION_CHARS = 400

    def to_dict(self, summary=False):
        description = self.description
        if summary and description and len(description) > self.LIST_DESCRIPTION_CHARS:
            description = description[:self.LIST_DESCRIPTION_CHARS].rstrip() + '…'

        data = {
            'id': self.id,
            'title': self.title,
            'company': self.company,
            'location': self.location,
            'description': description,
            'description_truncated': bool(
                summary and self.description
                and len(self.description) > self.LIST_DESCRIPTION_CHARS
            ),
            'job_url': self.job_url,
            'source': self.source,
            'salary_min': self.salary_min,
            'salary_max': self.salary_max,
            'job_type': self.job_type,
            'date_posted':_iso(self.date_posted),
            'date_scraped':_iso(self.date_scraped),
            'is_remote': self.is_remote,
            'is_favorite': self.is_favorite,
            'is_applied': self.is_applied,
            'is_hidden': self.is_hidden,
            'application_status': self.application_status,
            'notes': self.notes,
            'applied_date':_iso(self.applied_date),
            'match_score': self.match_score,
            'is_everify': self.is_everify,
            'opt_field_related': self.opt_field_related,
            'sponsorship_screen': self.sponsorship_screen,
            'h1b_lca_count': self.h1b_lca_count,
            'wage_level': self.wage_level,
            'employer_match_conf': self.employer_match_conf,
            'opt_fit_score': self.opt_fit_score,
            'worksite_city': self.worksite_city,
            'worksite_state': self.worksite_state,
            'metro': self.metro,
            'metro_code': self.metro_code,
            'location_opportunity_score': self.location_opportunity_score,
            'competition_score': self.competition_score,
            'rank_score': self.rank_score,
            'in_target_states': self.in_target_states,
            'required_years': self.required_years,
            'exp_hard_drop': self.exp_hard_drop,
            'location_blocked': bool(self.location_blocked),
            'role_blocked': bool(self.role_blocked),
            'market': self.market,
            'salary_predicted': self.salary_predicted,
            'description_partial': self.description_partial,
            'created_at':_iso(self.created_at),
            'updated_at':_iso(self.updated_at)}
        data.update({
            'source_url': self.source_url,
            'application_url': self.application_url,
            'application_url_status': self.application_url_status or 'unknown',
            'application_url_checked_at': _iso(self.application_url_checked_at),
            # Apply Now needs both a link checked live AND an eligibility gate
            # of `ready` (services/eligibility). A row scored before the gate
            # existed has no verdict, which is not the same as `ready`.
            'can_apply': bool(
                self.application_url
                and self.application_url_status == 'verified'
                and (self.eligibility() or {}).get('status') == 'ready'
            ),
            'can_apply_label': _gated_apply_label(
                self.application_url, self.application_url_status,
                self.eligibility(),
            ),
            'apply_status_detail': _gated_apply_detail(
                self.application_url, self.application_url_status,
                self.eligibility(),
            ),
            'eligibility': _eligibility_summary(self.eligibility()),
            'apply_link': _apply_link_summary(self),
            # The experience requirement in the posting's words, for the
            # detail view only (a regex pass over the full description).
            'experience_requirement': None if summary else _experience_requirement(self),
            'date_posted_origin': self.date_posted_origin or 'unknown',
            'source_updated_at': _iso(self.source_updated_at),
            'source_first_seen_at': _iso(self.source_first_seen_at),
            'source_upstream': self.source_upstream,
            'requisition_id': self.requisition_id,
            'closing_date': _iso(self.closing_date),
            'discovered_at':_iso(self.date_scraped),
            'last_verified_at':_iso(self.last_verified_at),
            'verification_status': self.verification_status or 'unverified',
            'is_expired': bool(self.is_expired),
            'dedupe_key': self.dedupe_key,
            'duplicate_of_id': self.duplicate_of_id,
            'alt_source_urls': _load_json(self.alt_source_urls, []),
            'first_seen':_iso(self.first_seen),
            'last_seen':_iso(self.last_seen),
            'source_count': self.source_count or 1,
            'source_list': _load_json(self.source_list, []),
            'possible_repost': bool(self.possible_repost),
            'sponsorship_status': self.sponsorship_status or 'unknown',
            'sponsorship_evidence': self.sponsorship_evidence,
            'sponsorship_evidence_source': self.sponsorship_evidence_source,
            'sponsorship_reason': self.sponsorship_reason,
            'role_family': self.role_family,
            # Human label, resolving pre-V2 stored values through the alias
            # map so a legacy 'AI_DATA' row still renders a real family name.
            'role_family_label': _family_label(self.role_family),
            'role_tier': self.role_tier,
            'seniority_level': self.seniority_level,
            'remote_type': self.remote_type or 'unknown',
            'candidate_match_score': self.candidate_match_score,
            'opportunity_score': self.opportunity_score,
            'job_quality_score': self.job_quality_score,
            'final_score': self.final_score,
            'match_breakdown': _load_json(self.match_breakdown, {}),
            'match_reasons': _load_json(self.match_reasons, []),
            'match_gaps': _load_json(self.match_gaps, []),
            'match_risks': _load_json(self.match_risks, []),
            'opportunity_breakdown': _load_json(self.opportunity_breakdown, {}),
            'quality_flags': _load_json(self.quality_flags, []),
            'scored_at':_iso(self.scored_at),
            'is_not_interested': bool(self.is_not_interested),
            'salary_display': self._salary_display(),
            # Phase 2 / 5 / 9 / 10
            'application_priority_score': self.application_priority_score,
            'application_recommendation': self.application_recommendation,
            'application_readiness_score': self.application_readiness_score,
            'application_effort_estimate': self.application_effort_estimate,
            'competition_signal': self.competition_signal,
            'applicant_count': self.applicant_count,
            'applicant_count_source': self.applicant_count_source,
            'competition_captured_at': _iso(self.competition_captured_at),
            'competition_breakdown': _load_json(self.competition_breakdown, {}),
            'readiness_breakdown': _load_json(self.readiness_breakdown, {}),
            'skill_gap_matrix': _load_json(self.skill_gap_matrix, []),
            'hidden_fit': bool(self.hidden_fit),
            'recommendation': (
                self.application_recommendation or 'watch'
            ),
            'application_readiness': self.application_readiness_score,
            # V3 — Industry intelligence
            'industry': self.industry,
            'industry_label': self.industry_label,
            'under_the_radar': bool(self.under_the_radar),
            'industry_opportunity': self.industry_opportunity or 'UNKNOWN',
            'industry_opportunity_score': self.industry_opportunity_score,
            'industry_evidence': _load_json(self.industry_evidence, []),
            # V3 — Golden opportunity
            'golden_opportunity_score': self.golden_opportunity_score,
            # V3 — Contact intelligence
            'recommended_contact': _load_json(self.recommended_contact_json, None),
        })

        # ---- Freshness, always computed against *now* -----------------------
        # Serving the stored columns here is what used to make a job posted 14
        # days ago render as "Posted 6-24 hours ago". Rediscovery does not
        # reset any of this; only `date_posted` feeds it.
        from services.freshness import BUCKET_LABELS, human_age

        hours, bucket = self.live_freshness()
        data['freshness_hours'] = hours
        data['freshness_bucket'] = bucket or 'unknown'
        data['freshness_label'] = BUCKET_LABELS.get(bucket or 'unknown')
        # §11 display category (NEW / RECENT / AGING / STALE / UNKNOWN).
        # Coarser bands over the same posting age; the fine `freshness_bucket`
        # above still drives the opportunity score.
        from services.freshness import (CATEGORY_DESCRIPTIONS, CATEGORY_LABELS,
                                        category_for)
        category = category_for(hours)
        data['freshness_category'] = category
        data['freshness_category_label'] = CATEGORY_LABELS.get(category)
        data['freshness_category_detail'] = CATEGORY_DESCRIPTIONS.get(category)
        data['posted_age_days'] = None if hours is None else hours // 24
        data['posted_age_text'] = (
            human_age(self.date_posted) if self.date_posted else 'Posting date unknown'
        )
        data['posted_date_known'] = self.date_posted is not None
        # Discovery is reported separately and labelled as discovery, so the UI
        # can say "we first saw this 3 days ago" without implying it was posted
        # then.
        data['first_seen_age_text'] = (
            human_age(self.first_seen or self.date_scraped)
            if (self.first_seen or self.date_scraped) else None
        )
        data['last_seen_age_text'] = (
            human_age(self.last_seen) if self.last_seen else None
        )
        data['rediscovered'] = bool(
            self.last_seen and self.first_seen and self.last_seen > self.first_seen
        )

        # ---- V2 §15 scores + their explanations -----------------------------
        # Each score ships with its breakdown so a card can show *why*.
        data['hidden_role_score'] = self.hidden_role_score
        data['hidden_role_reason'] = self.hidden_role_reason
        data['hidden_role_breakdown'] = _load_json(self.hidden_role_breakdown, None)
        data['discovery_score'] = self.discovery_score
        data['discovery_breakdown'] = _load_json(self.discovery_breakdown, None)
        data['priority_breakdown'] = _load_json(self.priority_breakdown, None)
        data['match_confidence'] = self.match_confidence
        data['match_measured_weight'] = self.match_measured_weight
        data['description_source'] = self.description_source
        data['description_fetched_at'] = _iso(self.description_fetched_at)
        # True when too little of the posting could be read to rate fit — the
        # UI uses this to explain why a job sits in REVIEW.
        # Tri-state on purpose. `False` means "we read the posting and the
        # score is trustworthy"; a row never re-scored has no basis for that
        # claim, so it reports `None` and the card shows "confidence unknown".
        # Returning False here let unscored rows render as assessed.
        from config.settings import Config as _Config
        data['match_is_provisional'] = (
            None if self.match_measured_weight is None
            else self.match_measured_weight < _Config.PRIORITY_CONFIDENCE_MIN_WEIGHT
        )
        # Rows scored by the pre-V2 four-band engine still hold 'APPLY' or
        # 'WATCH'. Serve the canonical five-band value so the UI badge does
        # not fall back to "Unknown" for every job scored before this change.
        from services.priority import canonical_action
        data['application_recommendation'] = (
            canonical_action(self.application_recommendation)
            or self.application_recommendation
        )

        # ---- Lifecycle status, also computed against *now* ------------------
        # Serving the stored column would let a posting that aged past the
        # policy overnight keep reporting ACTIVE until the next refresh.
        lifecycle = self.live_lifecycle_status()
        data['lifecycle_status'] = lifecycle['status']
        data['lifecycle_label'] = lifecycle['label']
        data['lifecycle_reason'] = lifecycle['reason']
        return data

    def _salary_display(self):
        """Never invent a salary. Predicted values are labelled as such."""
        if not self.salary_min and not self.salary_max:
            return 'Unknown'
        if self.salary_min and self.salary_max:
            base = f'${self.salary_min:,} - ${self.salary_max:,}'
        else:
            base = f'${(self.salary_min or self.salary_max):,}'
        if self.salary_predicted:
            return f'{base} (estimated by source)'
        return base

    def __repr__(self):
        return f'<Job {self.title} at {self.company}>'


class SearchLog(db.Model):
    __tablename__ = 'search_logs'
    __table_args__ = (
        db.Index('idx_searchlog_source', 'source'),
        db.Index('idx_searchlog_status', 'status'),
        db.Index('idx_searchlog_started', 'started_at'),
    )
    
    id = db.Column(db.Integer, primary_key=True)
    source = db.Column(db.String(50))
    keyword = db.Column(db.String(255))
    location = db.Column(db.String(255))
    jobs_found = db.Column(db.Integer, default=0)
    status = db.Column(db.String(50))  # success, failed, in_progress
    error_message = db.Column(db.Text)
    started_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    completed_at = db.Column(db.DateTime)
    
    def to_dict(self):
        return {
            'id': self.id,
            'source': self.source,
            'keyword': self.keyword,
            'location': self.location,
            'jobs_found': self.jobs_found,
            'status': self.status,
            'error_message': self.error_message,
            'started_at':_iso(self.started_at),
            'completed_at':_iso(self.completed_at)}


class UserProfile(db.Model):
    __tablename__ = 'user_profile'
    __table_args__ = (
        db.Index('idx_userprofile_email', 'email'),
    )
    
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255))
    email = db.Column(db.String(255))
    github_url = db.Column(db.String(500))
    linkedin_url = db.Column(db.String(500))
    resume_path = db.Column(db.String(500))
    target_role = db.Column(db.String(255))
    
    # OPT timeline fields
    grad_date = db.Column(db.Date, nullable=True)
    opt_start_date = db.Column(db.Date, nullable=True)
    stem_eligible = db.Column(db.Boolean, default=True)
    unemployment_days = db.Column(db.Integer, default=0)
    current_location = db.Column(db.String(255), nullable=True)
    
    created_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
    
    def to_dict(self):
        return {
            'id': self.id,
            'name': self.name,
            'email': self.email,
            'github_url': self.github_url,
            'linkedin_url': self.linkedin_url,
            'resume_path': self.resume_path,
            'target_role': self.target_role,
            'grad_date':_iso(self.grad_date),
            'opt_start_date':_iso(self.opt_start_date),
            'stem_eligible': self.stem_eligible,
            'unemployment_days': self.unemployment_days,
            'current_location': self.current_location,
        }


class EVerifyEmployer(db.Model):
    __tablename__ = 'everify_employer'
    __table_args__ = (
        db.Index('idx_everify_normalized', 'normalized_name'),
        db.Index('idx_everify_state', 'state'),
    )
    
    id = db.Column(db.Integer, primary_key=True)
    employer_name = db.Column(db.String(500), nullable=False)
    normalized_name = db.Column(db.String(500), nullable=False)
    city = db.Column(db.String(255))
    state = db.Column(db.String(100))
    last_updated = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))
    
    def to_dict(self):
        return {
            'id': self.id,
            'employer_name': self.employer_name,
            'normalized_name': self.normalized_name,
            'city': self.city,
            'state': self.state,
            'last_updated':_iso(self.last_updated),
        }


class SponsorHistory(db.Model):
    __tablename__ = 'sponsor_history'
    __table_args__ = (
        db.Index('idx_sponsor_normalized', 'normalized_name'),
        db.Index('idx_sponsor_year', 'fiscal_year'),
    )
    
    id = db.Column(db.Integer, primary_key=True)
    employer_name = db.Column(db.String(500), nullable=False)
    normalized_name = db.Column(db.String(500), nullable=False)
    fiscal_year = db.Column(db.Integer)
    lca_count = db.Column(db.Integer)
    approvals = db.Column(db.Integer)
    denials = db.Column(db.Integer)
    median_wage = db.Column(db.Integer)
    prevailing_wage_level = db.Column(db.Integer)
    
    def to_dict(self):
        return {
            'id': self.id,
            'employer_name': self.employer_name,
            'normalized_name': self.normalized_name,
            'fiscal_year': self.fiscal_year,
            'lca_count': self.lca_count,
            'approvals': self.approvals,
            'denials': self.denials,
            'median_wage': self.median_wage,
            'prevailing_wage_level': self.prevailing_wage_level,
        }


class MetroSocLca(db.Model):
    """Aggregate DOL LCA filings by CBSA metro × SOC × fiscal year."""
    __tablename__ = 'metro_soc_lca'
    __table_args__ = (
        db.Index('idx_metro_soc_year', 'metro_code', 'soc_code', 'fiscal_year'),
        db.Index('idx_metro_soc_metro', 'metro_code'),
    )

    id = db.Column(db.Integer, primary_key=True)
    metro_code = db.Column(db.String(16), nullable=False)
    metro_name = db.Column(db.String(255), nullable=False)
    soc_code = db.Column(db.String(16), nullable=False)
    fiscal_year = db.Column(db.Integer, nullable=False)
    filing_count = db.Column(db.Integer, default=0)
    employer_count = db.Column(db.Integer, default=0)
    top5_employer_share = db.Column(db.Float, default=0.0)  # 0.0–1.0
    metro_size_proxy = db.Column(db.Integer, default=0)  # all-SOC filings in metro/FY

    def to_dict(self):
        return {
            'id': self.id,
            'metro_code': self.metro_code,
            'metro_name': self.metro_name,
            'soc_code': self.soc_code,
            'fiscal_year': self.fiscal_year,
            'filing_count': self.filing_count,
            'employer_count': self.employer_count,
            'top5_employer_share': self.top5_employer_share,
            'metro_size_proxy': self.metro_size_proxy,
        }


class MetroOpportunity(db.Model):
    """Precomputed location opportunity score per metro (DE SOCs, last 3 FY)."""
    __tablename__ = 'metro_opportunity'
    __table_args__ = (
        db.Index('idx_metro_opp_code', 'metro_code', unique=True),
    )

    id = db.Column(db.Integer, primary_key=True)
    metro_code = db.Column(db.String(16), nullable=False)
    metro_name = db.Column(db.String(255), nullable=False)
    sponsor_density = db.Column(db.Float)       # 0–100 normalized
    concentration_penalty = db.Column(db.Float) # 0–100 (top5 share * 100)
    location_opportunity_score = db.Column(db.Float)  # density − penalty
    de_filing_count = db.Column(db.Integer, default=0)
    employer_count = db.Column(db.Integer, default=0)
    top5_employer_share = db.Column(db.Float, default=0.0)
    flag = db.Column(db.String(64), nullable=True)  # high_opportunity / high_competition
    updated_at = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc))

    def to_dict(self):
        return {
            'metro_code': self.metro_code,
            'metro_name': self.metro_name,
            'sponsor_density': self.sponsor_density,
            'concentration_penalty': self.concentration_penalty,
            'location_opportunity_score': self.location_opportunity_score,
            'de_filing_count': self.de_filing_count,
            'employer_count': self.employer_count,
            'top5_employer_share': self.top5_employer_share,
            'flag': self.flag,
            'updated_at':_iso(self.updated_at),
        }


class ProfileSkill(db.Model):
    """A skill the candidate can actually claim. Seeded from Config, editable."""
    __tablename__ = 'profile_skill'
    __table_args__ = (
        db.Index('idx_profileskill_name', 'name', unique=True),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    category = db.Column(db.String(50))
    proficiency = db.Column(db.Integer, default=3)  # 1-5, drives skill weighting
    years = db.Column(db.Float, nullable=True)
    is_active = db.Column(db.Boolean, default=True)
    # professional | project | stated. A resume may present only
    # 'professional' skills as work experience.
    evidence = db.Column(db.String(20), nullable=True)

    def to_dict(self):
        return {
            'id': self.id, 'name': self.name, 'category': self.category,
            'proficiency': self.proficiency, 'years': self.years,
            'is_active': self.is_active, 'evidence': self.evidence,
        }


class ProfileExperience(db.Model):
    """Real work experience only. Never auto-populated with invented roles."""
    __tablename__ = 'profile_experience'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(255), nullable=False)
    company = db.Column(db.String(255))
    location = db.Column(db.String(255))
    start_date = db.Column(db.Date, nullable=True)
    end_date = db.Column(db.Date, nullable=True)
    is_current = db.Column(db.Boolean, default=False)
    employment_type = db.Column(db.String(50))  # full-time | internship | co-op
    description = db.Column(db.Text)
    skills_used = db.Column(db.Text)  # JSON list
    created_at = db.Column(db.DateTime, default=_utcnow)

    def to_dict(self):
        return {
            'id': self.id, 'title': self.title, 'company': self.company,
            'location': self.location,
            'start_date':_iso(self.start_date),
            'end_date':_iso(self.end_date),
            'is_current': self.is_current,
            'employment_type': self.employment_type,
            'description': self.description,
            'skills_used': _load_json(self.skills_used, []),
        }


class ProfileEducation(db.Model):
    __tablename__ = 'profile_education'

    id = db.Column(db.Integer, primary_key=True)
    degree = db.Column(db.String(50))   # MS | BS | PhD
    field = db.Column(db.String(255))
    school = db.Column(db.String(255))
    gpa = db.Column(db.Float, nullable=True)
    start_date = db.Column(db.Date, nullable=True)
    end_date = db.Column(db.Date, nullable=True)
    is_current = db.Column(db.Boolean, default=False)

    def to_dict(self):
        return {
            'id': self.id, 'degree': self.degree, 'field': self.field,
            'school': self.school, 'gpa': self.gpa,
            'start_date':_iso(self.start_date),
            'end_date':_iso(self.end_date),
            'is_current': self.is_current,
        }


class ProfileProject(db.Model):
    __tablename__ = 'profile_project'

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    description = db.Column(db.Text)
    tech_stack = db.Column(db.Text)  # JSON list
    url = db.Column(db.String(500))
    # completed | in_progress. An in-progress project is never presented as
    # finished work.
    status = db.Column(db.String(20), default='completed')
    created_at = db.Column(db.DateTime, default=_utcnow)

    def to_dict(self):
        return {
            'id': self.id, 'name': self.name, 'description': self.description,
            'tech_stack': _load_json(self.tech_stack, []), 'url': self.url,
            'status': self.status or 'completed',
        }


class Preference(db.Model):
    """User-editable settings (locations, weights, schedule). JSON value."""
    __tablename__ = 'preference'
    __table_args__ = (
        db.Index('idx_pref_key', 'key', unique=True),
    )

    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), nullable=False)
    value = db.Column(db.Text)
    updated_at = db.Column(db.DateTime, default=_utcnow, onupdate=_utcnow)

    @property
    def parsed(self):
        return _load_json(self.value, None)

    def to_dict(self):
        return {'key': self.key, 'value': self.parsed,
                'updated_at':_iso(self.updated_at)}


class WatchlistCompany(db.Model):
    __tablename__ = 'watchlist_company'
    __table_args__ = (
        db.Index('idx_watchlist_norm', 'normalized_name', unique=True),
    )

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(255), nullable=False)
    normalized_name = db.Column(db.String(255), nullable=False)
    priority = db.Column(db.Integer, default=2)  # 1 = top target
    notes = db.Column(db.Text)
    # Evidence-based sponsorship info only; never assumed
    sponsorship_note = db.Column(db.Text, nullable=True)
    is_active = db.Column(db.Boolean, default=True)
    created_at = db.Column(db.DateTime, default=_utcnow)

    def to_dict(self):
        return {
            'id': self.id, 'name': self.name, 'priority': self.priority,
            'notes': self.notes, 'sponsorship_note': self.sponsorship_note,
            'is_active': self.is_active,
        }


class Application(db.Model):
    """One application per job. Created only when the user acts."""
    __tablename__ = 'application'
    __table_args__ = (
        db.Index('idx_app_job', 'job_id'),
        db.Index('idx_app_status', 'status'),
        db.Index('idx_app_followup', 'next_followup_date'),
    )

    STATUSES = [
        'NEW', 'SHORTLISTED', 'APPLYING', 'APPLIED', 'PHONE_SCREEN',
        'INTERVIEW', 'TECHNICAL', 'FINAL', 'OFFER', 'REJECTED',
        'WITHDRAWN', 'EXPIRED',
    ]

    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey('jobs.id'), nullable=False)
    company = db.Column(db.String(255))
    role = db.Column(db.String(255))
    application_url = db.Column(db.String(500))
    status = db.Column(db.String(24), default='NEW')
    date_applied = db.Column(db.DateTime, nullable=True)
    resume_version = db.Column(db.String(255))
    cover_letter = db.Column(db.Text)
    recruiter_name = db.Column(db.String(255))
    recruiter_email = db.Column(db.String(255))
    next_followup_date = db.Column(db.DateTime, nullable=True)
    followup_count = db.Column(db.Integer, default=0)
    interview_dates = db.Column(db.Text)  # JSON list of ISO strings
    notes = db.Column(db.Text)
    outcome = db.Column(db.String(50), nullable=True)
    created_at = db.Column(db.DateTime, default=_utcnow)
    updated_at = db.Column(db.DateTime, default=_utcnow, onupdate=_utcnow)

    job = db.relationship('Job', backref=db.backref('applications', lazy='select'))

    def to_dict(self):
        return {
            'id': self.id, 'job_id': self.job_id, 'company': self.company,
            'role': self.role, 'application_url': self.application_url,
            'status': self.status,
            'date_applied':_iso(self.date_applied),
            'resume_version': self.resume_version,
            'cover_letter': self.cover_letter,
            'recruiter_name': self.recruiter_name,
            'recruiter_email': self.recruiter_email,
            'next_followup_date': _iso(self.next_followup_date),
            'followup_count': self.followup_count,
            'interview_dates': _load_json(self.interview_dates, []),
            'notes': self.notes, 'outcome': self.outcome,
            'created_at':_iso(self.created_at),
        }


class ApplicationEvent(db.Model):
    __tablename__ = 'application_event'
    __table_args__ = (
        db.Index('idx_appevent_app', 'application_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    application_id = db.Column(db.Integer, db.ForeignKey('application.id'), nullable=False)
    event_type = db.Column(db.String(50))  # status_change | followup | note | interview
    from_status = db.Column(db.String(24))
    to_status = db.Column(db.String(24))
    detail = db.Column(db.Text)
    occurred_at = db.Column(db.DateTime, default=_utcnow)

    def to_dict(self):
        return {
            'id': self.id, 'application_id': self.application_id,
            'event_type': self.event_type, 'from_status': self.from_status,
            'to_status': self.to_status, 'detail': self.detail,
            'occurred_at':_iso(self.occurred_at),
        }


class Contact(db.Model):
    """A discovered professional contact for outreach (V3).

    Only legitimately public professional information is stored. Nothing here is
    ever fabricated: if a field is unknown it is left null and surfaced as
    UNKNOWN downstream. Each contact carries an evidence source URL and a
    confidence rather than an assumption.
    """
    __tablename__ = 'contact'
    __table_args__ = (
        db.Index('idx_contact_job', 'job_id'),
        db.Index('idx_contact_company', 'company'),
        db.Index('idx_contact_contacted', 'contact_status'),
    )

    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey('jobs.id'), nullable=False)
    company = db.Column(db.String(255))

    # ---- Identity (evidence-backed; never guessed) ---------------------
    contact_type = db.Column(db.String(32))      # hiring_manager | technical_recruiter | ...
    contact_name = db.Column(db.String(255), nullable=True)
    contact_role = db.Column(db.String(255), nullable=True)   # "Engineering Manager"
    source = db.Column(db.String(100))           # e.g. 'company_team_page'
    source_url = db.Column(db.String(500), nullable=True)
    discovered_at = db.Column(db.DateTime, default=_utcnow)
    confidence = db.Column(db.String(16), default='UNKNOWN')  # HIGH|MEDIUM|LOW|UNKNOWN
    evidence = db.Column(db.Text)                # JSON list of evidence strings

    # ---- Professional contact channel (public evidence only) -------------
    email = db.Column(db.String(255), nullable=True)
    email_state = db.Column(db.String(24), default='NOT_FOUND')  # VERIFIED_PUBLIC|PUBLIC_UNVERIFIED|PATTERN_INFERRED|NOT_FOUND|UNKNOWN
    email_source = db.Column(db.String(255), nullable=True)
    email_verified = db.Column(db.Boolean, default=False)
    email_discovered_at = db.Column(db.DateTime, nullable=True)
    linkedin_url = db.Column(db.String(500), nullable=True)

    # ---- Relevance + recommended type --------------------------------------
    contact_relevance_score = db.Column(db.Float, nullable=True)
    is_recommended = db.Column(db.Boolean, default=False)

    # ---- Outreach / contacted tracking (manual only; never auto-sends) -----
    contact_status = db.Column(db.String(20), default='NOT_CONTACTED')
    # NOT_CONTACTED | DRAFT_READY | CONTACTED | REPLIED | NO_RESPONSE |
    # FOLLOW_UP | NOT_RELEVANT
    contacted_at = db.Column(db.DateTime, nullable=True)
    contact_method = db.Column(db.String(16), nullable=True)  # EMAIL | LINKEDIN | FORM | OTHER
    message_draft = db.Column(db.Text, nullable=True)
    response_status = db.Column(db.String(24), nullable=True)
    follow_up_date = db.Column(db.DateTime, nullable=True)
    follow_up_count = db.Column(db.Integer, default=0)
    notes = db.Column(db.Text)
    created_at = db.Column(db.DateTime, default=_utcnow)
    updated_at = db.Column(db.DateTime, default=_utcnow, onupdate=_utcnow)

    job = db.relationship('Job', backref=db.backref('contacts', lazy='select'))

    def to_dict(self):
        return {
            'id': self.id, 'job_id': self.job_id, 'company': self.company,
            'contact_type': self.contact_type, 'contact_name': self.contact_name,
            'contact_role': self.contact_role, 'source': self.source,
            'source_url': self.source_url, 'confidence': self.confidence or 'UNKNOWN',
            'evidence': _load_json(self.evidence, []),
            'email': self.email, 'email_state': self.email_state or 'NOT_FOUND',
            'email_source': self.email_source,
            'email_verified': bool(self.email_verified),
            'email_discovered_at': _iso(self.email_discovered_at),
            'linkedin_url': self.linkedin_url,
            'contact_relevance_score': self.contact_relevance_score,
            'is_recommended': bool(self.is_recommended),
            'contact_status': self.contact_status or 'NOT_CONTACTED',
            'contacted_at':_iso(self.contacted_at),
            'contact_method': self.contact_method,
            'message_draft': self.message_draft,
            'response_status': self.response_status,
            'follow_up_date': _iso(self.follow_up_date),
            'follow_up_count': self.follow_up_count or 0,
            'notes': self.notes,
            'discovered_at':_iso(self.discovered_at),
            'created_at':_iso(self.created_at),
            'updated_at':_iso(self.updated_at),
        }


class Notification(db.Model):
    __tablename__ = 'notification'
    __table_args__ = (
        db.Index('idx_notif_read', 'is_read'),
        db.Index('idx_notif_created', 'created_at'),
        db.Index('idx_notif_dedupe', 'dedupe_key'),
    )

    id = db.Column(db.Integer, primary_key=True)
    kind = db.Column(db.String(50))
    # high_match | target_company | sponsorship_positive | followup_due |
    # saved_job_expiring | fresh_job
    title = db.Column(db.String(255))
    body = db.Column(db.Text)
    job_id = db.Column(db.Integer, nullable=True)
    application_id = db.Column(db.Integer, nullable=True)
    severity = db.Column(db.String(16), default='info')
    dedupe_key = db.Column(db.String(255), nullable=True)
    is_read = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=_utcnow)

    def to_dict(self):
        return {
            'id': self.id, 'kind': self.kind, 'title': self.title,
            'body': self.body, 'job_id': self.job_id,
            'application_id': self.application_id, 'severity': self.severity,
            'is_read': self.is_read,
            'created_at':_iso(self.created_at),
        }


class JobChange(db.Model):
    """One material change to a stored posting (services/changes).

    Kept small: the last ``Config.JOB_CHANGE_HISTORY_LIMIT`` per job. A change
    on a job the user applied to is an alert until acknowledged; the
    application row, its notes and its events are never touched by it.
    """
    __tablename__ = 'job_change'
    __table_args__ = (
        db.Index('idx_jobchange_job', 'job_id'),
        db.Index('idx_jobchange_alert', 'affects_application', 'acknowledged_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey('jobs.id'), nullable=False)
    field = db.Column(db.String(32), nullable=False)   # title|cohort|start_window|...
    old_value = db.Column(db.Text)
    new_value = db.Column(db.Text)
    evidence = db.Column(db.Text)                      # the posting's new wording
    source = db.Column(db.String(50))
    conflict = db.Column(db.Text, nullable=True)       # the conflict it introduces
    affects_application = db.Column(db.Boolean, default=False)
    detected_at = db.Column(db.DateTime, default=_utcnow)
    acknowledged_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        return {
            'id': self.id, 'job_id': self.job_id, 'field': self.field,
            'old_value': self.old_value, 'new_value': self.new_value,
            'evidence': self.evidence, 'source': self.source,
            'conflict': self.conflict,
            'affects_application': bool(self.affects_application),
            'detected_at': _iso(self.detected_at),
            'acknowledged_at': _iso(self.acknowledged_at),
        }


class SearchRun(db.Model):
    """One row per scrape run (manual or scheduled)."""
    __tablename__ = 'search_run'
    __table_args__ = (
        db.Index('idx_searchrun_started', 'started_at'),
    )

    id = db.Column(db.Integer, primary_key=True)
    trigger = db.Column(db.String(20), default='manual')  # manual | scheduled
    status = db.Column(db.String(20), default='running')  # running|completed|failed
    sources = db.Column(db.Text)  # JSON list
    keywords = db.Column(db.Text)  # JSON list
    jobs_discovered = db.Column(db.Integer, default=0)
    jobs_accepted = db.Column(db.Integer, default=0)   # genuinely new jobs
    jobs_matched = db.Column(db.Integer, default=0)    # passed the scoring gate
    jobs_rejected = db.Column(db.Integer, default=0)
    jobs_stale = db.Column(db.Integer, default=0)      # dropped for age at ingest
    duplicates = db.Column(db.Integer, default=0)
    sources_disabled = db.Column(db.Integer, default=0)
    sources_failed = db.Column(db.Integer, default=0)
    avg_match = db.Column(db.Float, nullable=True)
    strong_matches = db.Column(db.Integer, default=0)
    excellent_matches = db.Column(db.Integer, default=0)
    error_count = db.Column(db.Integer, default=0)
    error_summary = db.Column(db.Text)
    first_result_seconds = db.Column(db.Float, nullable=True)
    first_verified_seconds = db.Column(db.Float, nullable=True)
    first_shortlist_seconds = db.Column(db.Float, nullable=True)
    # {"complete": bool, "failed": [...], "timed_out": [...], "disabled": [...]}
    coverage_json = db.Column(db.Text, nullable=True)
    started_at = db.Column(db.DateTime, default=_utcnow)
    completed_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        return {
            'id': self.id, 'trigger': self.trigger, 'status': self.status,
            'first_verified_seconds': self.first_verified_seconds,
            'first_shortlist_seconds': self.first_shortlist_seconds,
            'coverage': _load_json(self.coverage_json, None),
            'sources': _load_json(self.sources, []),
            'keywords': _load_json(self.keywords, []),
            'jobs_discovered': self.jobs_discovered,
            'jobs_accepted': self.jobs_accepted,
            'jobs_matched': self.jobs_matched,
            'jobs_rejected': self.jobs_rejected,
            'jobs_stale': self.jobs_stale,
            'duplicates': self.duplicates,
            'sources_disabled': self.sources_disabled,
            'sources_failed': self.sources_failed,
            'duration_seconds': (
                round((self.completed_at - self.started_at).total_seconds(), 1)
                if (self.completed_at and self.started_at) else None
            ),
            'avg_match': self.avg_match,
            'strong_matches': self.strong_matches,
            'excellent_matches': self.excellent_matches,
            'error_count': self.error_count,
            'error_summary': self.error_summary,
            'first_result_seconds': self.first_result_seconds,
            'started_at':_iso(self.started_at),
            'completed_at':_iso(self.completed_at),
        }


class SourceRun(db.Model):
    """Per-source outcome inside a SearchRun — powers source quality metrics."""
    __tablename__ = 'source_run'
    __table_args__ = (
        db.Index('idx_sourcerun_run', 'search_run_id'),
        db.Index('idx_sourcerun_source', 'source'),
    )

    id = db.Column(db.Integer, primary_key=True)
    search_run_id = db.Column(db.Integer, db.ForeignKey('search_run.id'), nullable=True)
    source = db.Column(db.String(50), nullable=False)
    # success | empty | failed | disabled | running.
    # 'empty' and 'disabled' are deliberately distinct: a source that ran and
    # found nothing is a real answer, a source that could not run is a
    # configuration gap. Collapsing both into "success, 0 jobs" hides the gap.
    status = db.Column(db.String(20), default='success')
    jobs_discovered = db.Column(db.Integer, default=0)   # raw listings seen
    jobs_accepted = db.Column(db.Integer, default=0)     # stored as NEW jobs
    jobs_matched = db.Column(db.Integer, default=0)      # passed the scoring gate
    jobs_rejected = db.Column(db.Integer, default=0)     # dropped before storage
    rejected_breakdown = db.Column(db.Text)              # JSON {reason: count}
    duplicates = db.Column(db.Integer, default=0)
    expired = db.Column(db.Integer, default=0)
    missing_apply_url = db.Column(db.Integer, default=0)
    avg_match = db.Column(db.Float, nullable=True)
    duration_seconds = db.Column(db.Float, nullable=True)
    message = db.Column(db.Text)                         # why empty / disabled
    fetch_seconds = db.Column(db.Float, nullable=True)        # network wait
    process_seconds = db.Column(db.Float, nullable=True)      # filter/score/store
    first_batch_seconds = db.Column(db.Float, nullable=True)  # first batch stored
    error_message = db.Column(db.Text)
    started_at = db.Column(db.DateTime, default=_utcnow)
    completed_at = db.Column(db.DateTime, nullable=True)

    def to_dict(self):
        return {
            'id': self.id, 'search_run_id': self.search_run_id,
            'source': self.source, 'status': self.status,
            'jobs_discovered': self.jobs_discovered,
            'jobs_accepted': self.jobs_accepted,
            'jobs_matched': self.jobs_matched,
            'jobs_rejected': self.jobs_rejected,
            'rejected_breakdown': _load_json(self.rejected_breakdown, {}),
            'duplicates': self.duplicates, 'expired': self.expired,
            'missing_apply_url': self.missing_apply_url,
            'avg_match': self.avg_match,
            'duration_seconds': self.duration_seconds,
            'fetch_seconds': self.fetch_seconds,
            'process_seconds': self.process_seconds,
            'first_batch_seconds': self.first_batch_seconds,
            'message': self.message,
            'error_message': self.error_message,
            'started_at':_iso(self.started_at),
            'completed_at':_iso(self.completed_at),
        }


class ApplicationPrep(db.Model):
    """Generated application materials. Always reviewed by the user."""
    __tablename__ = 'application_prep'
    __table_args__ = (
        db.Index('idx_prep_job', 'job_id'),
    )

    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey('jobs.id'), nullable=False)
    resume_recommendation = db.Column(db.Text)
    resume_bullets = db.Column(db.Text)     # JSON list
    cover_letter = db.Column(db.Text)
    professional_summary = db.Column(db.Text)
    screening_questions = db.Column(db.Text)  # JSON list of {q, suggested, needs_review}
    highlight_skills = db.Column(db.Text)     # JSON list
    generated_at = db.Column(db.DateTime, default=_utcnow)

    def to_dict(self):
        return {
            'id': self.id, 'job_id': self.job_id,
            'resume_recommendation': self.resume_recommendation,
            'resume_bullets': _load_json(self.resume_bullets, []),
            'cover_letter': self.cover_letter,
            'professional_summary': self.professional_summary,
            'screening_questions': _load_json(self.screening_questions, []),
            'highlight_skills': _load_json(self.highlight_skills, []),
            'generated_at':_iso(self.generated_at),
        }


class UnparsedLocation(db.Model):
    __tablename__ = 'unparsed_location'
    __table_args__ = (
        db.Index('idx_unparsed_loc', 'location', unique=True),
    )

    id = db.Column(db.Integer, primary_key=True)
    location = db.Column(db.String(255), nullable=False)
    hit_count = db.Column(db.Integer, default=0)
    last_seen = db.Column(db.DateTime, default=lambda: datetime.now(timezone.utc),
                          onupdate=lambda: datetime.now(timezone.utc))


class ApiQuotaUsage(db.Model):
    """Calls sent to a metered API, one row per provider per UTC day.

    Written only by ``services.api_quota`` -- a call is counted before it is
    sent, so failed requests are included. Day, billing-cycle and lifetime
    usage are sums of these rows.
    """
    __tablename__ = 'api_quota_usage'
    __table_args__ = (
        db.UniqueConstraint('provider', 'day', name='uq_api_quota_usage_day'),
    )

    id = db.Column(db.Integer, primary_key=True)
    provider = db.Column(db.String(40), nullable=False)
    day = db.Column(db.String(10), nullable=False)  # YYYY-MM-DD, UTC
    calls = db.Column(db.Integer, nullable=False, default=0)


class ApiQuotaState(db.Model):
    """Per-provider quota bookkeeping: the one-off seed of calls made before
    tracking, a 429 pause, and the query-rotation cursor."""
    __tablename__ = 'api_quota_state'

    provider = db.Column(db.String(40), primary_key=True)
    seed_applied = db.Column(db.Integer, nullable=False, default=0)
    blocked_until = db.Column(db.String(40))  # ISO-8601 UTC
    block_reason = db.Column(db.String(200))
    cursor = db.Column(db.Integer, nullable=False, default=0)
