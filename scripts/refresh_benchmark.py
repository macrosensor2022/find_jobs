#!/usr/bin/env python
"""Measure one refresh cycle end to end, live or against saved responses.

    # Record a bounded live refresh (every HTTP response is saved):
    python scripts/refresh_benchmark.py --db COPY.db --record DIR
    # Replay the same responses, with their recorded latency:
    python scripts/refresh_benchmark.py --db COPY.db --replay DIR
    # Time the Today page against a running server:
    python scripts/refresh_benchmark.py --today http://127.0.0.1:8080

Recording happens at the ``requests`` transport (``HTTPAdapter.send``), the
layer every scraper, enrichment fetch and link check goes through, so a replay
exercises the same code path with the same bytes and the same per-request
wait. Two runs replayed from one recording are an apples-to-apples comparison
of the pipeline, not of the network on two different afternoons. A request
the recording does not hold raises ``ConnectionError`` (a transient failure
everywhere in the app) and is counted under ``replay_misses``.

It always runs ``backend.scheduler.run_daily_search`` — the one definition of
a discovery cycle (AGENTS.md #31) — and never touches ``instance/jobs.db``:
``--db`` is required and must not be the instance database.

Milestones are read from the database by a watcher thread while the run is
in flight: first stored new job, first new job with a verified link, and the
first new verified job that the shortlist puts in a primary section.
"""

import argparse
import hashlib
import io
import json
import os
import pickle
import statistics
import sys
import threading
import time
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: Shortlist sections that are *not* a match to act on.
NOT_A_MATCH = {'already_applied', 'restricted_leads', 'conflicts', 'timing_conflicts', 'other_roles',
               'cohort_2027', 'change_alerts'}


# ---------------------------------------------------------------------------
# Record / replay at the requests transport
# ---------------------------------------------------------------------------

class Tape:
    def __init__(self, path, mode):
        self.path, self.mode = path, mode
        self.lock = threading.Lock()
        self.entries = {}
        self.cursor = {}
        self.misses = []
        self.hits = 0
        self.index = None
        if mode == 'replay' and path.endswith('.sqlite'):
            # An indexed tape (--convert-tape): responses are read one at a
            # time instead of holding the whole recording in memory.
            import sqlite3
            self.index = sqlite3.connect(path, check_same_thread=False)
            self.counts = dict(self.index.execute('SELECT key, COUNT(*) FROM tape GROUP BY key'))
        elif mode == 'replay':
            with open(path, 'rb') as fh:
                self.entries = pickle.load(fh)
        elif os.path.exists(path):
            # Record appends to an existing tape: the first response held for
            # a request wins, so a later run replays the same bytes.
            with open(path, 'rb') as fh:
                self.entries = pickle.load(fh)
        self.recorded_new = 0

    @staticmethod
    def key(request):
        body = request.body or b''
        if isinstance(body, str):
            body = body.encode('utf-8')
        return f'{request.method} {request.url} {hashlib.sha1(body).hexdigest()[:12]}'

    def take(self, key):
        """The next recorded response for ``key`` (the last one repeats), or None."""
        with self.lock:
            count = (self.counts.get(key, 0) if self.index is not None
                     else len(self.entries.get(key) or ()))
            if not count:
                self.misses.append(key)
                return None
            index = min(self.cursor.get(key, 0), count - 1)
            self.cursor[key] = self.cursor.get(key, 0) + 1
            self.hits += 1
            if self.index is None:
                return self.entries[key][index]
            row = self.index.execute('SELECT item FROM tape WHERE key = ? AND seq = ?',
                                     (key, index)).fetchone()
        return pickle.loads(row[0])

    def save(self):
        if self.mode != 'record':
            return
        with self.lock, open(self.path, 'wb') as fh:
            pickle.dump(self.entries, fh)


def install(tape):
    import requests
    from requests.adapters import HTTPAdapter
    from requests.structures import CaseInsensitiveDict
    from requests.utils import get_encoding_from_headers

    real_send = HTTPAdapter.send

    def build(request, item):
        resp = requests.Response()
        resp.status_code = item['status']
        resp.headers = CaseInsensitiveDict(item['headers'])
        resp._content = item['content']
        resp._content_consumed = True
        resp.raw = io.BytesIO(item['content'])
        resp.url = request.url
        resp.reason = item.get('reason') or ''
        resp.encoding = get_encoding_from_headers(resp.headers)
        resp.request = request
        return resp

    def recording_send(self, request, **kwargs):
        key = Tape.key(request)
        started = time.perf_counter()
        try:
            resp = real_send(self, request, **kwargs)
            content = resp.content            # read now: replay serves bytes
        except Exception as exc:
            item = {'error': type(exc).__name__, 'message': str(exc)[:300],
                    'elapsed': time.perf_counter() - started}
            with tape.lock:
                tape.entries.setdefault(key, []).append(item)
                tape.recorded_new += 1
            raise
        item = {'status': resp.status_code, 'headers': dict(resp.headers),
                'content': content, 'reason': resp.reason,
                'elapsed': time.perf_counter() - started}
        with tape.lock:
            tape.entries.setdefault(key, []).append(item)
            tape.recorded_new += 1
        return resp

    def replaying_send(self, request, **kwargs):
        key = Tape.key(request)
        item = tape.take(key)
        if item is None:
            raise requests.exceptions.ConnectionError(f'not in recording: {key}')
        time.sleep(item['elapsed'])
        if 'error' in item:
            kind = getattr(requests.exceptions, item['error'], requests.exceptions.ConnectionError)
            raise kind(item['message'])
        return build(request, item)

    HTTPAdapter.send = recording_send if tape.mode == 'record' else replaying_send


# ---------------------------------------------------------------------------
# Milestone watcher
# ---------------------------------------------------------------------------

def _naive(value):
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def watch(app, started_at, t0, stop, marks):
    """Poll the database for the three milestones until ``stop`` is set."""
    from backend.models import Job, db
    from services.shortlist import build_shortlist

    since = _naive(started_at)
    seen_verified = set()
    with app.app_context():
        while not stop.is_set():
            try:
                new = Job.query.filter(Job.first_seen >= since)
                if 'first_stored' not in marks and new.count():
                    marks['first_stored'] = time.perf_counter() - t0
                verified = new.filter(Job.application_url_status == 'verified').all()
                if verified and 'first_verified' not in marks:
                    marks['first_verified'] = time.perf_counter() - t0
                fresh = [j for j in verified if j.id not in seen_verified]
                if fresh and 'first_verified_shortlist' not in marks:
                    payload = build_shortlist(Job, rows=fresh)
                    for name, items in payload.items():
                        if name in NOT_A_MATCH or not isinstance(items, list):
                            continue
                        hit = next((e for e in items if isinstance(e, dict) and e.get('id')), None)
                        if hit:
                            marks['first_verified_shortlist'] = time.perf_counter() - t0
                            marks['first_verified_shortlist_job'] = (
                                f"{hit.get('title')} — {hit.get('company')} [{name}]")
                            break
                    seen_verified.update(j.id for j in fresh)
                db.session.remove()
            except Exception as exc:              # the run decides, not the watcher
                marks.setdefault('watch_errors', []).append(str(exc)[:200])
                db.session.rollback()
            stop.wait(0.25)


def run_refresh(args):
    if os.path.abspath(args.db).lower() == os.path.join(ROOT, 'instance', 'jobs.db').lower():
        sys.exit('Refusing to benchmark against instance/jobs.db; pass a copy.')
    os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.abspath(args.db).replace('\\', '/')
    os.environ['JOBTRACKER_DISABLE_STARTUP_TASKS'] = '1'
    os.environ['SCHEDULE_ENABLED'] = 'false'
    if args.deadline:
        os.environ['SOURCE_FETCH_DEADLINE_SECONDS'] = str(args.deadline)
    code = os.path.abspath(args.code_dir or ROOT)
    sys.path.insert(0, code)
    os.chdir(code)

    tape = Tape(args.record or args.replay, 'record' if args.record else 'replay')
    install(tape)

    from backend.app import app
    from backend.models import SearchRun
    from backend import scheduler
    from config.settings import Config

    assert Config.SQLALCHEMY_DATABASE_URI == os.environ['DATABASE_URL'], 'DB path mismatch'
    print(f'code: {code}\ndb:   {Config.SQLALCHEMY_DATABASE_URI}\nmode: {tape.mode}', flush=True)

    marks, stop = {}, threading.Event()
    started_at = datetime.now(timezone.utc)
    t0 = time.perf_counter()
    watcher = threading.Thread(target=watch, args=(app, started_at, t0, stop, marks), daemon=True)
    watcher.start()
    results = scheduler.run_daily_search(app, trigger='manual')
    total = time.perf_counter() - t0
    stop.set()
    watcher.join(timeout=10)
    tape.save()

    with app.app_context():
        run = SearchRun.query.order_by(SearchRun.id.desc()).first()
        run_dict = run.to_dict() if run else {}
    sources = {
        name: {k: (r or {}).get(k) for k in ('status', 'total_found', 'new_jobs',
                                               'matched_jobs', 'duplicates',
                                               'duration_seconds', 'message')}
        for name, r in (results.get('sources') or {}).items()
    }
    report = {
        'mode': tape.mode,
        'code_dir': code,
        'total_refresh_seconds': round(total, 1),
        'scrape_seconds': results.get('duration_seconds'),
        'first_stored_seconds': round(marks['first_stored'], 1) if 'first_stored' in marks else None,
        'first_verified_seconds': round(marks['first_verified'], 1) if 'first_verified' in marks else None,
        'first_verified_shortlist_seconds': (round(marks['first_verified_shortlist'], 1)
                                             if 'first_verified_shortlist' in marks else None),
        'first_verified_shortlist_job': marks.get('first_verified_shortlist_job'),
        'pipeline_first_result_seconds': results.get('first_result_seconds'),
        'pipeline_first_shortlist_seconds': results.get('first_shortlist_seconds'),
        'new_jobs': results.get('total_new_jobs'),
        'matched_jobs': results.get('total_matched_jobs'),
        'verify': results.get('verify'),
        'enrichment': results.get('enrichment'),
        'sources': sources,
        'search_run': {k: run_dict.get(k) for k in ('status', 'sources_failed', 'sources_disabled',
                                                    'error_summary')},
        'replay_hits': tape.hits,
        'replay_misses': len(tape.misses),
        'replay_miss_keys': tape.misses[:20],
        'recorded_requests': tape.recorded_new,
        'watch_errors': marks.get('watch_errors', [])[:3],
    }
    text = json.dumps(report, indent=2, default=str)
    print(text)
    if args.out:
        with open(args.out, 'w', encoding='utf-8') as fh:
            fh.write(text)


# ---------------------------------------------------------------------------
# Today page load
# ---------------------------------------------------------------------------

def time_today(base, repeat):
    """What the browser does on Today: shortlist and briefing in parallel, then
    dashboard, notifications and refresh status once the briefing returns."""
    import requests
    from concurrent.futures import ThreadPoolExecutor

    def get(path):
        started = time.perf_counter()
        resp = requests.get(base + path, timeout=120)
        resp.raise_for_status()
        return time.perf_counter() - started

    runs = []
    for _ in range(repeat):
        t0 = time.perf_counter()
        with ThreadPoolExecutor(4) as pool:
            page = pool.submit(get, '/')
            shortlist = pool.submit(get, '/api/shortlist')
            briefing = pool.submit(get, '/api/briefing?limit=10&realistic=true')
            briefing.result()
            rest = [pool.submit(get, p) for p in ('/api/dashboard?', '/api/notifications?unread=true',
                                                  '/api/refresh/status')]
            for f in rest + [page, shortlist]:
                f.result()
        runs.append({'shortlist': shortlist.result(), 'full': time.perf_counter() - t0})
    report = {
        'repeat': repeat,
        'shortlist_median_s': round(statistics.median(r['shortlist'] for r in runs), 2),
        'full_page_median_s': round(statistics.median(r['full'] for r in runs), 2),
        'full_page_max_s': round(max(r['full'] for r in runs), 2),
    }
    print(json.dumps(report, indent=2))
    return report


# ---------------------------------------------------------------------------
# Tape indexing and the shared judge
# ---------------------------------------------------------------------------

def convert_tape(src, dst):
    """Rewrite a pickled tape as an indexed SQLite file (one row per response).

    The pickle is a single dict and cannot be streamed, so a replay held all of
    it in memory (a 459 MB tape was enough to get a replay killed). The bytes
    and their order per request are unchanged."""
    import sqlite3
    if os.path.exists(dst):
        sys.exit(f'{dst} exists; remove it first')
    with open(src, 'rb') as fh:
        entries = pickle.load(fh)
    con = sqlite3.connect(dst)
    con.execute('CREATE TABLE tape (key TEXT NOT NULL, seq INTEGER NOT NULL, item BLOB NOT NULL, '
                'PRIMARY KEY (key, seq))')
    rows = 0
    for key in list(entries):
        items = entries.pop(key)
        con.executemany('INSERT INTO tape VALUES (?, ?, ?)',
                        [(key, i, pickle.dumps(item, protocol=pickle.HIGHEST_PROTOCOL))
                         for i, item in enumerate(items)])
        rows += len(items)
    con.commit()
    con.close()
    print(f'{dst}: {rows} responses')


def judge(db_path):
    """One definition of "first verified shortlist match" for any code version.

    The in-run watcher asks the shortlist of the code being timed, so two
    versions are each judged by their own rules. This reads a finished run's
    database instead: the jobs first seen during the run whose link was
    verified during it are rescored and classified by *this* checkout's
    shortlist on a throwaway copy, and the milestone is the earliest
    ``last_verified_at`` among those it places in a primary section
    (confirmed / likely / early-career)."""
    import shutil
    import sqlite3
    if os.path.abspath(db_path).lower() == os.path.join(ROOT, 'instance', 'jobs.db').lower():
        sys.exit('Refusing to judge instance/jobs.db; pass a copy.')
    copy = db_path + '.judge.db'
    for suffix in ('', '-wal', '-shm'):
        if os.path.exists(copy + suffix):
            os.remove(copy + suffix)
    src = sqlite3.connect(f'file:{db_path}?mode=ro', uri=True)
    dst = sqlite3.connect(copy)
    src.backup(dst)
    dst.close()
    src.close()
    os.environ['DATABASE_URL'] = 'sqlite:///' + os.path.abspath(copy).replace('\\', '/')
    os.environ['JOBTRACKER_DISABLE_STARTUP_TASKS'] = '1'
    os.environ['SCHEDULE_ENABLED'] = 'false'
    sys.path.insert(0, ROOT)

    from backend.app import app
    from backend.models import Job, Preference, SearchRun, WatchlistCompany, db
    from services.rescore import rescore_jobs
    from services.shortlist import CONFIRMED, EARLY, LIKELY, build_shortlist

    with app.app_context():
        run = SearchRun.query.order_by(SearchRun.id.desc()).first()
        started = _naive(run.started_at)
        rows = Job.query.filter(Job.first_seen >= started,
                                Job.application_url_status == 'verified',
                                Job.last_verified_at >= started).all()
        rescore_jobs(db.session, {'Job': Job, 'WatchlistCompany': WatchlistCompany,
                                  'Preference': Preference}, rows)
        payload = build_shortlist(Job, now=run.completed_at or run.started_at, rows=rows)
        primary = [e for name in (CONFIRMED, LIKELY, EARLY) for e in payload['groups'][name]]
        by_id = {j.id: j for j in rows}
        hits = sorted((((_naive(by_id[e['id']].last_verified_at) - started).total_seconds(), e, name)
                       for name in (CONFIRMED, LIKELY, EARLY) for e in payload['groups'][name]),
                      key=lambda hit: hit[0])
        report = {
            'db': db_path,
            'judge_code': ROOT,
            'run_started_at': started.isoformat(),
            'new_verified_jobs': len(rows),
            'primary_matches': len(primary),
            'first_verified_shortlist_seconds': round(hits[0][0], 1) if hits else None,
            'first_matches': [f'{round(t, 1)}s {e["title"]} — {e["company"]} [{name}]'
                              for t, e, name in hits[:5]],
        }
    print(json.dumps(report, indent=2, default=str))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--db', help='SQLite database copy to run against')
    parser.add_argument('--record', help='tape file to record HTTP responses into')
    parser.add_argument('--replay', help='tape file to replay HTTP responses from')
    parser.add_argument('--code-dir', help='run another checkout of the code (default: this one)')
    parser.add_argument('--deadline', type=float, help='SOURCE_FETCH_DEADLINE_SECONDS for this run')
    parser.add_argument('--out', help='write the JSON report here')
    parser.add_argument('--today', help='time the Today page against this server URL')
    parser.add_argument('--repeat', type=int, default=5)
    parser.add_argument('--convert-tape', nargs=2, metavar=('PICKLE', 'SQLITE'),
                        help='index a recorded tape so a replay reads responses on demand')
    parser.add_argument('--judge', help='score a finished run database with one fixed '
                                        'definition of "first verified shortlist match"')
    args = parser.parse_args()
    if args.convert_tape:
        convert_tape(*args.convert_tape)
        return
    if args.judge:
        report = judge(args.judge)
        if args.out:
            with open(args.out, 'w', encoding='utf-8') as fh:
                json.dump(report, fh, indent=2, default=str)
        return
    if args.today:
        report = time_today(args.today.rstrip('/'), args.repeat)
        if args.out:
            with open(args.out, 'w', encoding='utf-8') as fh:
                json.dump(report, fh, indent=2)
        return
    if not args.db or not (args.record or args.replay):
        parser.error('--db and one of --record / --replay are required')
    run_refresh(args)


if __name__ == '__main__':
    main()
