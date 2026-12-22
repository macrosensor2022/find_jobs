"""Persistent call allowances for metered job-search APIs (Adzuna, JSearch).

The per-run ``MAX_*_CALLS`` caps reset with every run, so on their own they
said nothing about a 25-call trial or a monthly plan. This module is the one
place that does:

* Usage is one row per provider per UTC day (``api_quota_usage``). The day,
  billing-cycle and lifetime figures are all sums of those rows, so there is
  no second counter to drift.
* ``QuotaGate.take()`` reserves a call *before* the request is sent, inside a
  write transaction. A failed request, an SSL retry or a crash mid-request
  has therefore already been counted: usage can only be over-stated, never
  under-stated. Scheduled, manual, startup and concurrent runs -- in this
  process or another -- serialize on the same SQLite write lock.
* No limits configured means no requests (``Quota not configured``), never
  "unlimited". A missing quota store means no requests either.
* ``<P>_QUOTA_USED_BEFORE`` records calls made before tracking existed. It is
  added once, to the day it is first applied; raising it later adds only the
  difference. Usage is never initialised below what is known.

Configuration (per provider prefix ``ADZUNA`` / ``JSEARCH``):
    <P>_QUOTA_TOTAL       lifetime allowance that does not renew (trials)
    <P>_QUOTA_DAILY       calls per UTC day
    <P>_QUOTA_CYCLE       calls per billing cycle
    <P>_QUOTA_RESET_DAY   day of month (UTC) the billing cycle restarts
    <P>_QUOTA_USED_BEFORE calls already spent before tracking began
    <P>_MANUAL_RUN_CALLS  per-run cap for a manual run
"""

from __future__ import annotations

import calendar
import logging
from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy import text

from config.settings import Config

logger = logging.getLogger(__name__)

STATE_NOT_CONFIGURED = 'not_configured'
STATE_REACHED = 'reached'
STATE_OK = 'ok'

# Triggers a person started. Everything else (scheduled / cron / interval /
# startup) is automatic.
MANUAL_TRIGGERS = ('manual',)


class QuotaExhausted(Exception):
    """No call may be sent; the message says why."""


def _cfg(provider):
    return (getattr(Config, 'API_QUOTAS', {}) or {}).get(provider)


def is_metered(provider):
    return _cfg(provider) is not None


def missing_limits(provider):
    """Required limit settings that are unset. Names only."""
    cfg = _cfg(provider) or {}
    return [f'{provider.upper()}_QUOTA_{key.upper()}' for key in cfg.get('required', ())
            if cfg.get(key) in (None, '')]


def _today(now):
    return now.astimezone(timezone.utc).date()


def cycle_start(day: date, reset_day: int) -> date:
    """First day of the billing cycle containing ``day``."""
    def clamp(y, m):
        return date(y, m, min(reset_day, calendar.monthrange(y, m)[1]))
    start = clamp(day.year, day.month)
    if day >= start:
        return start
    y, m = (day.year - 1, 12) if day.month == 1 else (day.year, day.month - 1)
    return clamp(y, m)


def next_cycle_start(day: date, reset_day: int) -> date:
    start = cycle_start(day, reset_day)
    y, m = (start.year + 1, 1) if start.month == 12 else (start.year, start.month + 1)
    return date(y, m, min(reset_day, calendar.monthrange(y, m)[1]))


def _engine(engine=None):
    if engine is not None:
        return engine
    from backend.models import db
    return db.engine  # RuntimeError outside an app context


def _ensure_rows(conn, provider, today):
    """Create today's usage row and the state row. Both are writes, so the
    transaction holds SQLite's write lock from here to commit."""
    conn.execute(text(
        'INSERT OR IGNORE INTO api_quota_state (provider, seed_applied, cursor) '
        'VALUES (:p, 0, 0)'), {'p': provider})
    conn.execute(text(
        'INSERT OR IGNORE INTO api_quota_usage (provider, day, calls) '
        'VALUES (:p, :d, 0)'), {'p': provider, 'd': today.isoformat()})


def _apply_seed(conn, provider, today):
    cfg = _cfg(provider)
    wanted = int(cfg.get('used_before') or 0)
    applied = conn.execute(text(
        'SELECT seed_applied FROM api_quota_state WHERE provider = :p'),
        {'p': provider}).scalar() or 0
    if wanted > applied:
        conn.execute(text(
            'UPDATE api_quota_usage SET calls = calls + :n '
            'WHERE provider = :p AND day = :d'),
            {'n': wanted - applied, 'p': provider, 'd': today.isoformat()})
        conn.execute(text(
            'UPDATE api_quota_state SET seed_applied = :w WHERE provider = :p'),
            {'w': wanted, 'p': provider})


def _evaluate(conn, provider, now):
    """Usage, limits and the verdict, read inside the caller's transaction."""
    cfg = _cfg(provider)
    today = _today(now)

    def used_since(start=None):
        sql = 'SELECT COALESCE(SUM(calls), 0) FROM api_quota_usage WHERE provider = :p'
        params = {'p': provider}
        if start is not None:
            sql += ' AND day >= :s'
            params['s'] = start.isoformat()
        return int(conn.execute(text(sql), params).scalar() or 0)

    total_used = used_since()
    day_used = used_since(today)
    reset_day = cfg.get('reset_day')
    c_start = cycle_start(today, int(reset_day)) if reset_day else None
    cycle_used = used_since(c_start) if c_start else None
    state = conn.execute(text(
        'SELECT blocked_until, block_reason FROM api_quota_state WHERE provider = :p'),
        {'p': provider}).first()

    info = {
        'provider': provider, 'used_total': total_used, 'used_today': day_used,
        'used_cycle': cycle_used,
        'cycle_start': c_start.isoformat() if c_start else None,
        'limits': {k: cfg.get(k) for k in ('total', 'daily', 'cycle')},
        'reset_day': reset_day,
        'manual_run_calls': cfg.get('manual_run_calls'),
        'missing': missing_limits(provider),
    }
    remaining = []
    reasons = []
    if cfg.get('total') is not None:
        left = cfg['total'] - total_used
        remaining.append(left)
        if left <= 0:
            reasons.append(f'trial allowance used ({total_used} of {cfg["total"]} calls; '
                           'it does not renew)')
    if cfg.get('daily') is not None:
        left = cfg['daily'] - day_used
        remaining.append(left)
        if left <= 0:
            reasons.append(f'daily limit used ({day_used} of {cfg["daily"]}); '
                           'resets 00:00 UTC')
    if cfg.get('cycle') is not None and c_start:
        left = cfg['cycle'] - cycle_used
        remaining.append(left)
        if left <= 0:
            reasons.append(f'billing-cycle limit used ({cycle_used} of {cfg["cycle"]}); '
                           f'resets {next_cycle_start(today, int(reset_day)).isoformat()}')
    blocked_until = _parse_dt(state[0]) if state else None
    if blocked_until and blocked_until > now:
        reasons.append(f'{state[1] or "provider refused"}; paused until '
                       f'{blocked_until.strftime("%Y-%m-%d %H:%M UTC")}')
        remaining.append(0)

    info['remaining'] = max(0, min(remaining)) if remaining else None
    if info['missing']:
        info['state'] = STATE_NOT_CONFIGURED
        info['reason'] = ('Quota not configured: set ' + ', '.join(info['missing'])
                          + ' in .env and restart (no requests are sent until then)')
    elif reasons:
        info['state'] = STATE_REACHED
        info['reason'] = 'Quota reached: ' + '; '.join(reasons)
    else:
        info['state'] = STATE_OK
        info['reason'] = None
    info['summary'] = _summary(info)
    return info


def _parse_dt(value):
    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _summary(info):
    limits = info['limits']
    parts = []
    if limits.get('total') is not None:
        parts.append(f'{info["used_total"]} of {limits["total"]} trial calls used')
    if limits.get('daily') is not None:
        parts.append(f'{info["used_today"]} of {limits["daily"]} today')
    if limits.get('cycle') is not None and info['used_cycle'] is not None:
        parts.append(f'{info["used_cycle"]} of {limits["cycle"]} this cycle '
                     f'(since {info["cycle_start"]})')
    if not parts:
        parts.append(f'{info["used_total"]} calls recorded')
    if info.get('manual_run_calls'):
        parts.append(f'manual runs capped at {info["manual_run_calls"]} call'
                     + ('' if info['manual_run_calls'] == 1 else 's'))
    return '; '.join(parts)


def status(provider, engine=None, now=None):
    """Quota verdict for the Sources page and the run gate. Writes only the
    bookkeeping rows (today's row, the one-off seed)."""
    if not is_metered(provider):
        return None
    now = now or datetime.now(timezone.utc)
    with _engine(engine).begin() as conn:
        _ensure_rows(conn, provider, _today(now))
        _apply_seed(conn, provider, _today(now))
        return _evaluate(conn, provider, now)


class QuotaGate:
    """Reserves one call per request for one provider. Thread-safe: it holds an
    Engine (not a session), so fetch worker threads can use it without an app
    context."""

    def __init__(self, provider, engine):
        self.provider = provider
        self.engine = engine

    def take(self, now=None):
        now = now or datetime.now(timezone.utc)
        today = _today(now)
        with self.engine.begin() as conn:
            _ensure_rows(conn, self.provider, today)
            _apply_seed(conn, self.provider, today)
            info = _evaluate(conn, self.provider, now)
            if info['state'] != STATE_OK:
                raise QuotaExhausted(info['reason'])
            conn.execute(text(
                'UPDATE api_quota_usage SET calls = calls + 1 '
                'WHERE provider = :p AND day = :d'),
                {'p': self.provider, 'd': today.isoformat()})
        return info['remaining'] - 1 if info['remaining'] is not None else None

    def block_until_reset(self, reason, now=None):
        """A 429: pause the provider until the next daily reset. Never retried
        inside the run that saw it."""
        now = now or datetime.now(timezone.utc)
        until = datetime.combine(_today(now) + timedelta(days=1), time(0),
                                 tzinfo=timezone.utc)
        with self.engine.begin() as conn:
            _ensure_rows(conn, self.provider, _today(now))
            conn.execute(text(
                'UPDATE api_quota_state SET blocked_until = :u, block_reason = :r '
                'WHERE provider = :p'),
                {'u': until.isoformat(), 'r': reason[:200], 'p': self.provider})
        logger.warning('%s paused until %s: %s', self.provider, until, reason)

    def cursor(self):
        with self.engine.begin() as conn:
            _ensure_rows(conn, self.provider, _today(datetime.now(timezone.utc)))
            return int(conn.execute(text(
                'SELECT cursor FROM api_quota_state WHERE provider = :p'),
                {'p': self.provider}).scalar() or 0)

    def advance(self, steps):
        if steps <= 0:
            return
        with self.engine.begin() as conn:
            conn.execute(text(
                'UPDATE api_quota_state SET cursor = cursor + :n WHERE provider = :p'),
                {'n': steps, 'p': self.provider})


def rotated(items, start):
    """``items`` starting at ``start`` (mod len), wrapping round. A limited
    budget then covers successive searches across runs instead of repeating
    the first one."""
    items = list(items)
    if not items:
        return items
    k = start % len(items)
    return items[k:] + items[:k]


def run_cap(provider, configured_cap, trigger):
    """Per-run call cap for this trigger."""
    cfg = _cfg(provider) or {}
    cap = int(configured_cap)
    manual = cfg.get('manual_run_calls')
    if trigger in MANUAL_TRIGGERS and manual is not None:
        cap = min(cap, int(manual))
    return cap
