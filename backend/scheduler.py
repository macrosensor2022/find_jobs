"""Discovery refresh scheduler.

Uses APScheduler when available and falls back to a plain daemon thread so the
app never fails to start because of a missing optional dependency. The job runs
inside the Flask app context and reuses the same scrape path as the UI button,
so there is exactly one code path for "run a search".

The cycle, in production
------------------------
::

    app starts
        -> startup pass (unless a run finished inside the grace window)
        -> fetch every enabled source, normalize, dedupe, verify, score
        -> refresh freshness + lifecycle for the whole table
        -> wait SCHEDULE_INTERVAL_HOURS (7)
        -> repeat

A tick that lands while a scrape is still running is *skipped*, not queued:
both paths claim the same process-wide slot in :mod:`backend.scrape_state`, and
the skip is recorded rather than swallowed.

Everything in here is driven by the configured interval. Tests drive the clock
instead of waiting: `_compute_next_run` and `_should_run_on_startup` are pure
functions of (now, interval, last run), so a seven-hour cycle can be exercised
in milliseconds without shortening the production interval.
"""

import logging
import threading
import time
from datetime import datetime, timedelta, timezone

logger = logging.getLogger(__name__)

_scheduler = None
_fallback_thread = None
_stop_event = threading.Event()
#: What `start()` resolved. Read by `status()` so the API can report the real
#: cadence rather than re-deriving it and possibly disagreeing.
_active_schedule = {}
#: Next fire time for the fallback timer thread, which — unlike APScheduler —
#: has no job store to ask.
_fallback_next_run = None
_fallback_lock = threading.Lock()


def _load_schedule(Preference, Config):
    """Resolve schedule settings.

    Precedence, applied per key:

        explicit environment variable  >  stored DB preference  >  code default

    The stored preference used to win unconditionally. It is seeded once on
    first run, so after that editing ``SCHEDULE_ENABLED`` in ``.env`` had no
    effect at all — the value was read, then silently overwritten by the row.

    Environment now wins where it was explicitly set, which keeps ``.env`` an
    honest contract while leaving every unset key editable from the UI.
    """
    defaults = {
        'enabled': Config.SCHEDULE_ENABLED,
        'mode': Config.SCHEDULE_MODE,
        'hour': Config.SCHEDULE_HOUR,
        'minute': Config.SCHEDULE_MINUTE,
        'interval_hours': Config.SCHEDULE_INTERVAL_HOURS,
        'timezone': Config.SCHEDULE_TIMEZONE,
        'sources': list(Config.DAILY_SOURCES),
    }
    env_keys = getattr(Config, 'SCHEDULE_ENV_KEYS', {})
    overridden = []
    try:
        row = Preference.query.filter_by(key='schedule').first()
        if row and isinstance(row.parsed, dict):
            for key, value in row.parsed.items():
                if value is None:
                    continue
                env_name = env_keys.get(key)
                if env_name and Config.env_overrides(env_name):
                    overridden.append(env_name)
                    continue
                defaults[key] = value
    except Exception:
        logger.debug('Could not read schedule preference; using defaults')
    if overridden:
        logger.info(
            'Schedule: environment overrides stored preference for %s',
            ', '.join(sorted(set(overridden))),
        )
    return defaults


def _next_daily_after(now, hour, minute):
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return target


def resolve_interval_hours(value, minimum=None):
    """Clamp a configured interval to something a scheduler can honour.

    A preference row holding ``0`` — or a typo — would otherwise turn the
    scheduler into a busy loop re-fetching the same listings forever.
    """
    from config.settings import Config

    minimum = (
        float(getattr(Config, 'SCHEDULE_MIN_INTERVAL_HOURS', 1))
        if minimum is None else float(minimum)
    )
    try:
        hours = float(value)
    except (TypeError, ValueError):
        hours = float(Config.SCHEDULE_INTERVAL_HOURS)
    if hours < minimum:
        logger.warning(
            'Refresh interval %.3gh is below the %.3gh floor; using the floor',
            hours, minimum,
        )
        return minimum
    return hours


def _compute_next_run(now, interval_hours, last_run_at=None):
    """When the next interval refresh is due.

    Pure, and deliberately so: the seven-hour cycle is tested by advancing
    `now` rather than by waiting, and by shortening nothing in production.

    ``last_run_at`` anchors the cycle to the last completed refresh, so
    restarting the app does not push the next run a full interval into the
    future every time. A `last_run_at` already more than one interval old is
    due immediately.
    """
    interval = timedelta(hours=resolve_interval_hours(interval_hours))
    if last_run_at is None:
        return now + interval
    if last_run_at.tzinfo is None:
        last_run_at = last_run_at.replace(tzinfo=timezone.utc)
    target = last_run_at + interval
    if target <= now:
        return now
    return target


def _should_run_on_startup(now, last_run_at, grace_hours, enabled=True):
    """True when the app should discover immediately rather than wait.

    The point is that opening the site after it has been down does not show
    yesterday's jobs until a full interval elapses. The grace window is what
    stops a developer restarting the server five times from firing five
    scrapes: a run that completed inside the window is recent enough.
    """
    if not enabled:
        return False
    if last_run_at is None:
        return True
    if last_run_at.tzinfo is None:
        last_run_at = last_run_at.replace(tzinfo=timezone.utc)
    return (now - last_run_at) >= timedelta(hours=float(grace_hours))


def last_completed_run_at(app):
    """Completion time of the most recent finished discovery run, or None.

    Read from the persisted ``SearchRun`` history, not from the in-memory
    scrape state — the in-memory copy is empty on every fresh process and would
    make each restart look like "never refreshed".
    """
    try:
        with app.app_context():
            from backend.models import SearchRun

            run = (
                SearchRun.query.filter(SearchRun.completed_at.isnot(None))
                .order_by(SearchRun.completed_at.desc())
                .first()
            )
            if run is None or run.completed_at is None:
                return None
            completed = run.completed_at
            return (
                completed.replace(tzinfo=timezone.utc)
                if completed.tzinfo is None else completed
            )
    except Exception:
        logger.debug('Could not read the last completed run', exc_info=True)
        return None


def _timezone(name):
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        logger.warning('Unknown timezone %r; scheduling in UTC', name)
        from datetime import timezone as _tz
        return _tz.utc


def run_daily_search(app, trigger='scheduled', claimed=False):
    """Execute one full scheduled run: scrape, verify, notify.

    Claims the same process-wide scrape slot the "Run search now" button uses.
    A scheduled tick that lands mid-scrape is skipped rather than queued —
    running the same sources twice minutes apart finds nothing the first run
    did not, and two writers on one SQLite file is how the lock errors start.

    ``claimed=True`` says the caller already holds the slot. The HTTP refresh
    endpoint claims it inside the request so it can answer 409 truthfully;
    checking ``is_running()`` and *then* spawning a thread leaves a window in
    which two callers both see "idle" and both get a 202, even though only one
    of them ends up scraping.
    """
    from backend import scrape_state

    with app.app_context():
        from backend.models import (
            Application, Job, Notification, Preference, WatchlistCompany, db,
        )
        from config.settings import Config
        from scrapers.job_scraper_manager import JobScraperManager
        from services.notifications import generate_notifications

        schedule = _load_schedule(Preference, Config)
        sources = schedule.get('sources') or list(Config.DAILY_SOURCES)
        # Env wins over the stored schedule (#9): a metered source stays out
        # of automatic runs until its budget is set, whatever the row says.
        excluded = set(Config.SCHEDULE_EXCLUDED_SOURCES)
        if excluded:
            sources = [s for s in sources if s not in excluded]

        # Discovery matrix (Phase 6). The rotating plan replaces a fixed
        # `SEARCH_KEYWORDS[:12]`, which was twelve Data Engineering phrases
        # and covered neither Database nor Cloud — the reason those two
        # families showed a single job each. The cursor advances every run so
        # successive runs work through different terms and markets.
        from services import discovery

        plan = discovery.next_plan(db.session, Preference)
        keywords = plan['terms'] or Config.SEARCH_KEYWORDS[:12]
        locations = plan['locations'] or list(Config.TARGET_LOCATIONS)
        logger.info(
            'DISCOVERY PLAN cursor=%s terms=%s locations=%s families=%s',
            plan['cursor'], len(keywords), len(locations),
            sorted(plan['coverage']),
        )

        params = {
            'sources': sources, 'keywords': keywords,
            'discovery_plan': {
                'cursor': plan['cursor'], 'coverage': plan['coverage'],
            },
        }
        try:
            if claimed:
                # Already ours. Fill in the detail the claiming caller could
                # not know yet — it had no discovery plan when it reserved.
                scrape_state.update_progress({
                    'sources_total': len(sources),
                    'message': f'Starting {trigger} refresh…',
                })
                scrape_state.set_params(params)
            else:
                scrape_state.begin(trigger=trigger, sources=sources, params=params)
        except scrape_state.ScrapeInProgress as busy:
            reason = (
                f"a {busy.state.get('trigger')} scrape started at "
                f"{busy.state.get('started_at')} is still running"
            )
            logger.info('SCRAPE SKIPPED — %s', reason)
            # Recorded, not swallowed: the next interval still fires normally,
            # and the dashboard can say the tick stood down rather than
            # leaving it looking like the scheduler missed a beat.
            scrape_state.record_skip(trigger, reason)
            return {'skipped': True, 'reason': reason}

        logger.info('SCRAPE START (%s): %s', trigger, sources)
        results = {}
        try:
            manager = JobScraperManager(
                db.session, min_match_score=25,
                progress_callback=scrape_state.update_progress,
            )
            results = manager.scrape_all(
                sources=sources,
                keywords=keywords,
                locations=locations,
                trigger=trigger,
            )
        except Exception as exc:
            logger.exception('Scheduled search failed')
            try:
                db.session.rollback()
            except Exception:
                pass
            scrape_state.fail(exc)
            return {'error': str(exc)}

        # Description enrichment (Phase 6). Newly discovered postings often
        # arrive as a stub; the employer's own ATS has the real text. Budgeted
        # so a scheduled run stays bounded, and failures are contained — one
        # refused tenant must never abort the run.
        try:
            from services.enrichment import enrich_jobs

            budget = int(getattr(Config, 'ENRICHMENT_BUDGET_PER_RUN', 40))
            enrich_summary = enrich_jobs(db.session, Job, limit=budget)
            results['enrichment'] = {
                k: enrich_summary.get(k)
                for k in ('attempted', 'enriched', 'gone', 'blocked',
                          'failed', 'empty', 'date_corrected')
            }
            logger.info('ENRICHMENT %s', results['enrichment'])
        except Exception:
            enrich_summary = {}
            logger.exception('Description enrichment failed')
            try:
                db.session.rollback()
            except Exception:
                pass

        # Rescore what enrichment just changed, through the one rescoring
        # path. Without this the employer's full text only reached the scores
        # at the next startup or `rescore_all.py`, and a relayed preview
        # (Freehire) stayed clamped at REVIEW after its full posting was read.
        changed_ids = (enrich_summary or {}).get('changed_ids') or []
        if changed_ids:
            try:
                from services.rescore import rescore_jobs

                rescored = rescore_jobs(
                    db.session,
                    {'Job': Job, 'WatchlistCompany': WatchlistCompany,
                     'Preference': Preference},
                    Job.query.filter(Job.id.in_(changed_ids)).all(),
                )
                results['enrichment_rescored'] = rescored.get('scored')
            except Exception:
                logger.exception('Rescore after enrichment failed')
                try:
                    db.session.rollback()
                except Exception:
                    pass

        # Verify application URLs for top ranked jobs (never invents URLs)
        try:
            from services.batch_verify import verify_top_jobs
            verify_summary = verify_top_jobs(
                Job, session=db.session,
                limit=int(getattr(Config, 'VERIFY_TOP_N', 25)),
            )
            results['verify'] = {
                k: verify_summary.get(k)
                for k in ('checked', 'verified', 'dead', 'blocked',
                          'redirected', 'unreachable', 'unknown')
            }
            # The eligibility gate reads the link state, so a check that just
            # verified (or killed) a link must reach the stored band now.
            checked_ids = [d['job_id'] for d in verify_summary.get('details') or []
                           if d.get('job_id')]
            if checked_ids:
                from services.rescore import rescore_jobs
                rescore_jobs(
                    db.session,
                    {'Job': Job, 'WatchlistCompany': WatchlistCompany,
                     'Preference': Preference},
                    Job.query.filter(Job.id.in_(checked_ids)).all(),
                )
        except Exception:
            logger.exception('Batch URL verification failed')
            try:
                db.session.rollback()
            except Exception:
                pass

        # Then the stricter employer-destination check for the shortlist's
        # cards (services/apply_link): the Apply button waits on it. Skipped
        # under test, where the suite is hermetic.
        if not getattr(Config, 'TESTING_MODE', False):
            try:
                from services import apply_link
                from services.shortlist import build_shortlist
                ids = apply_link.ids_to_check(Job, build_shortlist(Job))
                if ids:
                    results['apply_links'] = apply_link.check_jobs(
                        Job.query.filter(Job.id.in_(ids)).all(), db.session, Job)
            except Exception:
                logger.exception('Apply-destination checks failed')
                try:
                    db.session.rollback()
                except Exception:
                    pass

        try:
            created = generate_notifications(
                db, Job, Application, Notification, WatchlistCompany,
            )
            logger.info('Scheduled search created %d notifications', created)
        except Exception:
            logger.exception('Notification generation failed')
            try:
                db.session.rollback()
            except Exception:
                pass

        scrape_state.finish(
            results,
            message=(
                f"Scheduled run done — {results.get('total_new_jobs', 0)} new jobs"
            ),
            sources_total=len(sources),
        )
        logger.info(
            'SCRAPE COMPLETE (%s): %s new jobs',
            trigger, results.get('total_new_jobs', 0),
        )
        return results


def start(app):
    """Start the scheduler. Idempotent — a second call is a no-op.

    Flask's reloader and any accidental second ``start()`` would otherwise
    create a second scheduler, and two schedulers means two scrapes per tick.
    """
    global _scheduler, _fallback_thread, _active_schedule

    from backend.models import Preference
    from config.settings import Config

    if _scheduler is not None or (
        _fallback_thread is not None and _fallback_thread.is_alive()
    ):
        logger.info('Scheduler already running; not starting a second one')
        return _scheduler or _fallback_thread

    with app.app_context():
        schedule = _load_schedule(Preference, Config)

    if not schedule.get('enabled'):
        logger.info('Search scheduler disabled by configuration')
        _active_schedule = {'enabled': False}
        return None

    mode = schedule.get('mode', Config.SCHEDULE_MODE)
    hour = int(schedule.get('hour', 7))
    minute = int(schedule.get('minute', 0))
    interval_hours = resolve_interval_hours(
        schedule.get('interval_hours', Config.SCHEDULE_INTERVAL_HOURS)
    )
    tz_name = schedule.get('timezone', 'America/New_York')

    if mode == 'daily':
        sch_desc = 'daily at %02d:%02d %s' % (hour, minute, tz_name)
    else:
        sch_desc = 'every %.3g hours (%s)' % (interval_hours, tz_name)

    _active_schedule = {
        'enabled': True,
        'mode': mode,
        'hour': hour,
        'minute': minute,
        'interval_hours': interval_hours,
        'timezone': tz_name,
        'description': sch_desc,
    }

    _schedule_startup_pass(app, Config, interval_hours)

    try:
        from apscheduler.schedulers.background import BackgroundScheduler

        _scheduler = BackgroundScheduler(timezone=_timezone(tz_name))
        if mode == 'daily':
            _scheduler.add_job(
                lambda: run_daily_search(app),
                trigger='cron', hour=hour, minute=minute,
                id='search_feed', replace_existing=True,
                misfire_grace_time=3600, coalesce=True, max_instances=1,
            )
        else:
            _scheduler.add_job(
                lambda: run_daily_search(app),
                trigger='interval', hours=interval_hours,
                id='search_feed', replace_existing=True,
                misfire_grace_time=3600, coalesce=True, max_instances=1,
            )
        _scheduler.start()
        logger.info('Scheduler started via APScheduler for %s', sch_desc)
        return _scheduler
    except ImportError:
        logger.info('APScheduler not installed; using the built-in timer thread')

    tzinfo = _timezone(tz_name)

    def _loop():
        global _fallback_next_run
        while not _stop_event.is_set():
            now = datetime.now(tzinfo)
            if mode == 'daily':
                target = _next_daily_after(now, hour, minute)
                desc = 'daily search at %02d:%02d' % (hour, minute)
            else:
                target = now + timedelta(hours=interval_hours)
                desc = 'search every %.3gh' % interval_hours
            with _fallback_lock:
                _fallback_next_run = target
            wait_seconds = (target - now).total_seconds()
            logger.info('Next search in %.1f hours (%s)', wait_seconds / 3600, desc)
            if _stop_event.wait(wait_seconds):
                return
            try:
                run_daily_search(app)
            except Exception:
                logger.exception('Scheduled search crashed')
            # Avoid tight re-triggering immediately after a run.
            time.sleep(61)

    _fallback_thread = threading.Thread(
        target=_loop, daemon=True, name='daily-search-scheduler',
    )
    _fallback_thread.start()
    logger.info(
        'Daily scheduler thread started for %s', sch_desc
    )
    return _fallback_thread


def _schedule_startup_pass(app, Config, interval_hours):
    """Kick off one discovery pass shortly after boot, when one is due.

    Deferred by ``SCHEDULE_STARTUP_DELAY_SECONDS`` so the web server is
    answering requests before a scrape starts competing for the SQLite file —
    the dashboard stays usable while the first refresh runs.

    Skipped entirely when a run completed inside the grace window, so
    restarting the dev server does not re-scrape every time.
    """
    if not getattr(Config, 'SCHEDULE_RUN_ON_STARTUP', True):
        logger.info('Startup discovery pass disabled by configuration')
        return None

    grace = float(getattr(Config, 'SCHEDULE_STARTUP_GRACE_HOURS', interval_hours))
    last_run = last_completed_run_at(app)
    now = datetime.now(timezone.utc)
    if not _should_run_on_startup(now, last_run, grace):
        logger.info(
            'Startup discovery pass skipped — last refresh completed %s '
            '(inside the %.3gh grace window)', last_run, grace,
        )
        return None

    delay = int(getattr(Config, 'SCHEDULE_STARTUP_DELAY_SECONDS', 20))

    def _startup():
        if _stop_event.wait(delay):
            return
        logger.info('Running the startup discovery pass')
        try:
            run_daily_search(app, trigger='startup')
        except Exception:
            logger.exception('Startup discovery pass crashed')

    thread = threading.Thread(
        target=_startup, daemon=True, name='startup-discovery',
    )
    thread.start()
    logger.info(
        'Startup discovery pass queued in %ss (last refresh: %s)', delay, last_run,
    )
    return thread


def next_run_time():
    if _scheduler is not None:
        job = _scheduler.get_job('search_feed')
        if job and job.next_run_time:
            return job.next_run_time.isoformat()
    if _fallback_thread is not None and _fallback_thread.is_alive():
        # APScheduler keeps a job store to ask; the timer thread does not, so
        # it publishes its own target. Without this the Scheduler panel showed
        # "next run: —" whenever APScheduler was not installed.
        with _fallback_lock:
            return _fallback_next_run.isoformat() if _fallback_next_run else None
    return None


def status():
    """What the Scheduler panel needs: is it up, when did it last run, did it fail.

    Last-run facts come from the shared scrape state, so a scheduled run and a
    manual run report through the same fields.
    """
    from backend import scrape_state

    snapshot = scrape_state.snapshot()
    if _scheduler is not None:
        backend = 'apscheduler'
        running = _scheduler.running
    elif _fallback_thread is not None:
        backend = 'timer-thread'
        running = _fallback_thread.is_alive()
    else:
        backend, running = None, False

    return {
        'running': running,
        'backend': backend,
        # What `start()` actually resolved, so the UI reports the cadence in
        # force rather than re-reading config and possibly disagreeing with it.
        'mode': _active_schedule.get('mode'),
        'interval_hours': _active_schedule.get('interval_hours'),
        'schedule_description': _active_schedule.get('description'),
        'next_run_at': next_run_time(),
        'scrape_in_progress': snapshot['status'] == 'running',
        'current_trigger': snapshot.get('trigger'),
        'last_run_at': snapshot.get('last_completed_at'),
        'last_run_status': snapshot.get('last_status'),
        'last_run_trigger': snapshot.get('last_trigger'),
        'last_run_new_jobs': snapshot.get('last_new_jobs'),
        'last_run_error': snapshot.get('last_error'),
        # A tick that stood down rather than overlapping a running scrape.
        'last_skipped_at': snapshot.get('last_skipped_at'),
        'last_skipped_trigger': snapshot.get('last_skipped_trigger'),
        'last_skipped_reason': snapshot.get('last_skipped_reason'),
        'skipped_count': snapshot.get('skipped_count') or 0,
        # The scheduler lives inside the Flask process. Closing the terminal
        # that runs `python run.py` stops it; nothing runs while the app is down.
        'requires_app_running': True,
    }


def stop():
    """Shut down cleanly so Ctrl+C does not leave a thread behind."""
    global _scheduler, _fallback_thread, _active_schedule, _fallback_next_run

    _stop_event.set()
    _active_schedule = {}
    with _fallback_lock:
        _fallback_next_run = None
    if _scheduler is not None:
        try:
            _scheduler.shutdown(wait=False)
        except Exception:
            logger.debug('Scheduler shutdown raised', exc_info=True)
        _scheduler = None
    if _fallback_thread is not None:
        # Daemon thread; the stop event releases it from its wait().
        _fallback_thread = None
    _stop_event.clear()
