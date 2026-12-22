"""Consolidate duplicate jobs already stored in the database.

Groups rows by their dedupe key, keeps the posting from the most authoritative
source (official ATS over aggregator), records every alternate source URL on the
survivor, and points the losers at it via duplicate_of_id. Nothing is deleted,
so a mistaken merge can always be inspected.

    python scripts/dedupe_existing.py --dry-run
    python scripts/dedupe_existing.py
    python scripts/dedupe_existing.py --passes requisition   # one pass only
    python scripts/dedupe_existing.py --passes requisition --job-ids 1763 1765
    python scripts/dedupe_existing.py --unmerge 1180 --dry-run   # undo one merge
"""

import argparse
import json
import os
import sys
from collections import defaultdict

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.app import app  # noqa: E402
from backend.models import Job, db  # noqa: E402
from services.dedupe import (  # noqa: E402
    build_dedupe_key, company_looks_like_host, normalize_url, requisition_key,
    source_rank,
)


def _has_user_state(job):
    """The user acted on this row: it must stay the visible one."""
    return bool(job.is_favorite or job.is_applied or job.notes
                or (job.application_status or 'not_applied') != 'not_applied')


def _survivor_sort_key(job):
    """Best posting first: the row the user touched, trusted source, then
    richest data (a real employer name beats a relayed hostname), then
    oldest row."""
    return (
        0 if _has_user_state(job) else 1,
        -source_rank(job.source),  # SOURCE_PRIORITY: higher is more authoritative
        0 if job.application_url_status == 'verified' else 1,
        0 if job.date_posted else 1,
        1 if company_looks_like_host(job.company) else 0,
        -len(job.description or ''),
        job.id,
    )


PASSES = ('identity', 'apply url', 'requisition')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--passes', nargs='+', choices=PASSES, default=list(PASSES),
                        help='which grouping passes to run (default: all)')
    parser.add_argument('--job-ids', nargs='+', type=int, default=None,
                        help='only merge groups containing one of these job ids')
    parser.add_argument('--unmerge', nargs='+', type=int, default=None, metavar='ID',
                        help='undo the merge of these archived rows instead of merging')
    args = parser.parse_args()

    if args.unmerge:
        return _unmerge_main(args)

    with app.app_context():
        stats = {'merged': 0, 'groups': 0, 'rebuilt': 0}

        # Pass 1: identity key (company + normalized title + location).
        # Pass 2: identical apply URL, which catches one posting listed under
        # several locations.
        # Pass 3: same ATS tenant + requisition on another career site
        # (Workday, Oracle Cloud HCM), whatever company name the relay printed.
        for label, key_of in (
            ('identity', _identity_key),
            ('apply url', _url_key),
            ('requisition', _requisition_key),
        ):
            if label not in args.passes:
                continue
            groups = defaultdict(list)
            for job in Job.query.filter(Job.duplicate_of_id.is_(None)).all():
                if not job.dedupe_key:
                    rebuilt_key = build_dedupe_key(job)
                    if not args.dry_run:
                        job.dedupe_key = rebuilt_key
                    stats['rebuilt'] += 1
                key = key_of(job)
                if key:
                    groups[key].append(job)

            for members in groups.values():
                if len(members) < 2:
                    continue
                if args.job_ids and not any(m.id in args.job_ids for m in members):
                    continue
                stats['groups'] += 1
                members.sort(key=_survivor_sort_key)
                keeper, losers = members[0], members[1:]

                alternates = json.loads(keeper.alt_source_urls or '[]')
                for loser in losers:
                    entry = {
                        'source': loser.source,
                        'url': loser.application_url or loser.job_url,
                        'location': loser.location,
                    }
                    if entry['url'] and entry not in alternates:
                        alternates.append(entry)
                    if not args.dry_run:
                        loser.duplicate_of_id = keeper.id
                        loser.is_hidden = True
                        if (company_looks_like_host(keeper.company)
                                and not company_looks_like_host(loser.company)):
                            keeper.company = loser.company
                            keeper.dedupe_key = build_dedupe_key(keeper)
                    stats['merged'] += 1

                if not args.dry_run:
                    keeper.alt_source_urls = json.dumps(alternates)

                print(f'[{label}] {keeper.source:14s} keeps #{keeper.id} '
                      f'"{keeper.title[:40]}" @ {(keeper.company or "?")[:20]}'
                      '  <- ' + ', '.join(f'{l.source}#{l.id}' for l in losers))

            if not args.dry_run:
                db.session.commit()

        print(f"\ngroups with duplicates: {stats['groups']}")
        print(f"rows marked as duplicates: {stats['merged']}")
        print(f"dedupe keys rebuilt: {stats['rebuilt']}")
        if args.dry_run:
            print('(dry run — nothing was written)')


def unmerge(loser, keeper):
    """Undo one merge: the exact inverse of what `main` writes for a loser.

    The merge sets ``loser.duplicate_of_id`` and ``loser.is_hidden`` and adds
    the loser's link to ``keeper.alt_source_urls``; this clears the first two
    and removes only that link. Linked rows (applications, notifications) keep
    their ``job_id`` throughout -- nothing was moved, so nothing moves back.
    A keeper company copied from a hostname is left alone: it is the better
    name either way. Returns a list of human-readable changes.
    """
    if loser.duplicate_of_id != keeper.id:
        raise ValueError(f'#{loser.id} is not archived under #{keeper.id}')
    urls = {u for u in (loser.application_url, loser.job_url) if u}
    try:
        alternates = json.loads(keeper.alt_source_urls or '[]') or []
    except (TypeError, ValueError):
        alternates = []
    kept = [a for a in alternates
            if (a.get('url') if isinstance(a, dict) else a) not in urls]
    changes = [f'#{loser.id}.duplicate_of_id {loser.duplicate_of_id} -> None',
               f'#{loser.id}.is_hidden {loser.is_hidden} -> False',
               f'#{keeper.id}.alt_source_urls: removed {len(alternates) - len(kept)} '
               f'link(s), {len(kept)} kept']
    loser.duplicate_of_id = None
    loser.is_hidden = False
    keeper.alt_source_urls = json.dumps(kept) if kept else None
    return changes


def _unmerge_main(args):
    with app.app_context():
        for job_id in args.unmerge:
            loser = db.session.get(Job, job_id)
            if loser is None or loser.duplicate_of_id is None:
                print(f'#{job_id}: not an archived duplicate -- skipped')
                continue
            keeper = db.session.get(Job, loser.duplicate_of_id)
            for change in unmerge(loser, keeper):
                print(f'[unmerge] {change}')
        if args.dry_run:
            db.session.rollback()
            print('(dry run -- nothing was written)')
        else:
            db.session.commit()


def _identity_key(job):
    return job.dedupe_key or build_dedupe_key(job)


def _url_key(job):
    return normalize_url(job.application_url or job.job_url)


def _requisition_key(job):
    return requisition_key(job.application_url or job.job_url)


if __name__ == '__main__':
    main()
