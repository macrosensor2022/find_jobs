#!/usr/bin/env python
"""Check every slug in Config.ATS_BOARDS against its platform's public API.

Five of the sixteen originally configured boards were dead 404s and nothing
detected it: a board that 404s contributes zero jobs inside a source that
reports `success`, so it is indistinguishable from an employer with no open
roles.

This makes that check explicit and repeatable. It never writes to the
database and never invents a replacement slug — a dead board is reported so a
human can find the real one or remove it.

    python scripts/verify_ats_boards.py
    python scripts/verify_ats_boards.py --json
    python scripts/verify_ats_boards.py --slug palantir --platform lever

Exits non-zero when any configured board is unreachable, so it can be wired
into a health check.
"""

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import requests  # noqa: E402

from config.settings import Config  # noqa: E402

ENDPOINTS = {
    'greenhouse': 'https://boards-api.greenhouse.io/v1/boards/{slug}/jobs',
    'lever': 'https://api.lever.co/v0/postings/{slug}?mode=json',
    'ashby': 'https://api.ashbyhq.com/posting-api/job-board/{slug}',
}


def _count(platform, payload):
    """Number of postings in a platform payload, or None if unparseable."""
    try:
        if platform == 'lever':
            return len(payload) if isinstance(payload, list) else None
        if isinstance(payload, dict):
            return len(payload.get('jobs') or [])
    except (TypeError, AttributeError):
        return None
    return None


def check_board(platform, slug, timeout=20):
    """Fetch one board. Returns a dict; never raises."""
    platform = (platform or '').lower()
    result = {
        'platform': platform, 'slug': slug,
        'http_status': None, 'jobs': None, 'ok': False, 'error': None,
    }
    template = ENDPOINTS.get(platform)
    if not template:
        result['error'] = f'unsupported platform: {platform}'
        return result
    try:
        resp = requests.get(template.format(slug=slug), timeout=timeout)
    except Exception as exc:  # network, DNS, TLS
        result['error'] = f'{type(exc).__name__}: {exc}'[:200]
        return result

    result['http_status'] = resp.status_code
    if resp.status_code != 200:
        result['error'] = f'HTTP {resp.status_code}'
        return result
    try:
        result['jobs'] = _count(platform, resp.json())
    except ValueError:
        result['error'] = 'response was not JSON'
        return result
    result['ok'] = True
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--json', action='store_true', help='machine-readable output')
    parser.add_argument('--slug', help='check one slug instead of the configured list')
    parser.add_argument('--platform', help='platform for --slug')
    parser.add_argument('--timeout', type=float, default=20)
    args = parser.parse_args()

    if args.slug:
        if not args.platform:
            parser.error('--slug requires --platform')
        boards = [{'platform': args.platform, 'slug': args.slug, 'company': args.slug}]
    else:
        boards = list(getattr(Config, 'ATS_BOARDS', []) or [])

    results = []
    for board in boards:
        res = check_board(board.get('platform'), board.get('slug'), args.timeout)
        res['company'] = board.get('company')
        results.append(res)

    if args.json:
        print(json.dumps(results, indent=2))
    else:
        print(f'{"PLATFORM":<11} {"SLUG":<14} {"STATUS":<8} {"JOBS":>5}  COMPANY')
        print('-' * 62)
        for r in results:
            status = 'OK' if r['ok'] else (r['error'] or 'FAIL')
            jobs = '' if r['jobs'] is None else r['jobs']
            print(f'{r["platform"]:<11} {r["slug"]:<14} {status:<8} {jobs:>5}  '
                  f'{r.get("company") or ""}')

        broken = [r for r in results if not r['ok']]
        empty = [r for r in results if r['ok'] and not r['jobs']]
        print()
        print(f'{len(results) - len(broken)}/{len(results)} boards reachable.')
        if empty:
            print('Reachable but returning 0 postings (may use a different '
                  'embed, worth reviewing): '
                  + ', '.join(f'{r["platform"]}/{r["slug"]}' for r in empty))
        if broken:
            print('UNREACHABLE — fix or remove these in Config.ATS_BOARDS:')
            for r in broken:
                print(f'  {r["platform"]}/{r["slug"]}: {r["error"]}')

    return 1 if any(not r['ok'] for r in results) else 0


if __name__ == '__main__':
    sys.exit(main())
