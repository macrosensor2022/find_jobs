"""Batch verification of application URLs for top-ranked jobs.

Never invents URLs — only checks URLs already stored on Job rows.
"""

from __future__ import annotations

import logging
from typing import Iterable, List, Optional

from config.settings import Config
from services.briefing import applyable_query
from services.freshness import needs_reverification
from services.verification import apply_verification, verify_url

logger = logging.getLogger(__name__)


def select_jobs_to_verify(Job, limit: int = None, include_stale: bool = True) -> List:
    """Pick the jobs whose apply links the user is about to look at.

    Ordered by the *Today* ranking rather than by raw ``final_score``, so the
    links we spend checks on are the ones actually on screen. Verifying by
    final_score meant the Today list stayed almost entirely "Unable to verify"
    while budget went to jobs further down the Jobs page.
    """
    from services.briefing import today_rank_score

    limit = limit or int(getattr(Config, 'VERIFY_TOP_N', 25))
    candidates = applyable_query(Job, realistic=True).filter(
        Job.application_url.isnot(None),
        Job.application_url != '',
    ).order_by(
        Job.final_score.desc().nullslast(),
        Job.candidate_match_score.desc().nullslast(),
    ).limit(max(limit * 4, 60)).all()

    candidates.sort(key=lambda j: -today_rank_score(j))

    # Jobs likely to make the actionable shortlist are checked first: the
    # shortlist only offers "Apply now" on a verified employer link.
    try:
        from services.shortlist import shortlist_candidate_ids
        first = shortlist_candidate_ids(Job, limit=limit)
    except Exception:
        logger.exception('Could not rank shortlist candidates for verification')
        first = []
    if first:
        lead = {job.id: job for job in Job.query.filter(Job.id.in_(first)).all()}
        candidates = ([lead[i] for i in first if i in lead]
                      + [job for job in candidates if job.id not in lead])

    selected = []
    for job in candidates:
        status = (job.application_url_status or 'unknown').lower()
        if status == 'verified' and not (
            include_stale and needs_reverification(job.last_verified_at)
        ):
            continue
        # A dead link stays dead until the posting is rediscovered; re-checking
        # it every run wastes the budget that fresh links need.
        if status == 'dead':
            continue
        selected.append(job)
        if len(selected) >= limit:
            break
    return selected


def _verified_concurrently(jobs):
    """``(job, verify_url result | None)`` in input order.

    Only the network check runs in worker threads; the caller writes each
    result onto its own model, so the DB session never crosses threads.
    """
    from concurrent.futures import ThreadPoolExecutor

    urls = [job.application_url or job.job_url for job in jobs]
    workers = max(1, min(int(getattr(Config, 'VERIFY_CONCURRENCY', 6)), len(jobs) or 1))
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix='verify') as pool:
        futures = [pool.submit(verify_url, url) if url else None for url in urls]
        for job, future in zip(jobs, futures):
            yield job, (future.result() if future is not None else None)


def verify_jobs(jobs: Iterable, session=None, commit_every: int = 5) -> dict:
    """Verify a list of Job models. Returns a summary dict."""
    summary = {
        'checked': 0,
        'verified': 0,
        'dead': 0,
        'blocked': 0,
        'redirected': 0,
        'unreachable': 0,
        'unknown': 0,
        'details': [],
    }
    pending = 0
    jobs = list(jobs)
    for job, result in _verified_concurrently(jobs):
        if result is None:
            summary['unknown'] += 1
            continue
        apply_verification(job, result)
        summary['checked'] += 1
        status = result.get('url_status') or 'unknown'
        if status == 'verified':
            summary['verified'] += 1
        elif status == 'dead':
            summary['dead'] += 1
        elif status == 'blocked':
            summary['blocked'] += 1
        elif status == 'redirected':
            summary['redirected'] += 1
        elif status == 'unverified':
            summary['unreachable'] += 1
        else:
            summary['unknown'] += 1
        summary['details'].append({
            'job_id': job.id,
            'title': job.title,
            'url_status': status,
            'verification_status': result.get('verification_status'),
            'detail': result.get('detail'),
        })
        pending += 1
        if session is not None and pending >= commit_every:
            try:
                session.commit()
            except Exception:
                logger.exception('Commit during batch verify failed')
                try:
                    session.rollback()
                except Exception:
                    pass
            pending = 0

    if session is not None and pending:
        try:
            session.commit()
        except Exception:
            logger.exception('Final commit during batch verify failed')
            try:
                session.rollback()
            except Exception:
                pass

    logger.info(
        'VERIFICATION RESULT checked=%s verified=%s dead=%s blocked=%s '
        'redirected=%s unreachable=%s',
        summary['checked'], summary['verified'], summary['dead'],
        summary['blocked'], summary['redirected'], summary['unreachable'],
    )
    return summary


def verify_top_jobs(Job, session=None, limit: Optional[int] = None) -> dict:
    jobs = select_jobs_to_verify(Job, limit=limit)
    return verify_jobs(jobs, session=session)
