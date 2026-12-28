"""Best-effort slot-10 counts for the web demo, pinned to the request's replay clock."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import logging

from redis.exceptions import RedisError


# Two publication intervals at demo speed (1x). A paused replay keeps the same clock.
MAX_AGE = timedelta(seconds=120)
INLINE_BYTES = 64 * 1024
MAX_BYTES = 1024 * 1024
READ_BUDGET = 0.010
CACHE_SECONDS = 1.0
logger = logging.getLogger('uvicorn.error')


@dataclass
class _CachedCounts:
    key: tuple
    expires: float
    last_at: datetime
    cutoff: datetime
    items: dict
    raw: str | bytes | None = None


def _unique_fields(pairs):
    # Never let a duplicate items={} hide a corrupt or nonempty snapshot.
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('Duplicate exploration field')
    return fields


def _oversized(raw):
    return len(raw) > MAX_BYTES or (isinstance(raw, str) and not raw.isascii() and len(raw.encode()) > MAX_BYTES)


def _counts(raw, run, model, at):
    if not raw or _oversized(raw):
        return None
    row = json.loads(raw, object_pairs_hook=_unique_fields)
    if (not isinstance(row, dict) or row.get('run') != run or row.get('model') != model
            or type(row.get('slot')) is not int or row['slot'] != 10):
        return None
    cutoff = datetime.fromisoformat(row['cutoff'])
    if cutoff.tzinfo is None or not timedelta(0) <= at - cutoff <= MAX_AGE:
        return None
    items = row.get('items')
    # Only a valid snapshot with explicit items={} starts a new run's first draw.
    if not isinstance(items, dict):
        return None
    for pid, pair in items.items():
        if (not pid.isascii() or not pid.isdecimal() or pid.startswith('0') or len(pid) > 19
                or int(pid) >= 2**63 or not isinstance(pair, list) or len(pair) != 2):
            return None
        shown, clicked = pair
        if type(shown) is not int or type(clicked) is not int or not 0 <= clicked <= shown < 2**63:
            return None
    return cutoff, items


def _warn(state, reason):
    # A persistent bad key should not generate one message per home request.
    now = asyncio.get_running_loop().time()
    warnings = getattr(state, 'home_counts_warnings', {})
    if now >= warnings.get(reason, 0):
        warnings[reason] = now + 60
        state.home_counts_warnings = warnings
        logger.warning('home_exploration_skipped reason=%s max_bytes=%d', reason, MAX_BYTES)


def _validate(raw, key, at):
    try:
        return _counts(raw, key[0], key[1], at)
    except (ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None


async def _prepare_large(state, raw, key, at, expires):
    try:
        parsed = await asyncio.to_thread(_validate, raw, key, at)
        if parsed is None:
            state.home_counts_rejected = key, expires
            _warn(state, 'invalid_or_stale')
        elif asyncio.get_running_loop().time() < expires:
            cutoff, counts = parsed
            state.home_counts_cache = _CachedCounts(key, expires, at, cutoff, counts, raw)
        else:
            _warn(state, 'validation_timeout')
    finally:
        state.home_counts_validation = None


async def read_exploration_counts(state, bundle, snapshot, deadline):
    run, at = snapshot.get('replay_run_id'), snapshot.get('replay_at')
    store = getattr(state, 'online_stores', {}).get(0)
    if not run or not isinstance(at, datetime) or at.tzinfo is None or store is None:
        return None
    model = bundle.version.rec_model_version
    loop = asyncio.get_running_loop()
    stop = loop.time() + READ_BUDGET
    # Match the writer's unambiguous replay_key(run, model) contract.
    if any(not isinstance(value, str) or not value.strip() or ':' in value for value in (run, model)):
        return None
    if stop + state.rank_executor.min_rank_budget >= deadline:
        return None
    # A moving replay clock changes on every request. Share only the aggregate
    # within a replay second, never a user's ranking or a slot draw.
    key = (run, model, snapshot.get('redis_run_id'), at.replace(microsecond=0))
    cached = getattr(state, 'home_counts_cache', None)
    if cached and (cached.key[:3] != key[:3] or cached.last_at > at or at - cached.cutoff > MAX_AGE):
        cached = None
    if cached and cached.key == key and loop.time() < cached.expires:
        cached.last_at = at
        return cached.items
    state.home_counts_cache = None
    # Concurrent requests keep their ordinary ranking while one reader refreshes.
    if getattr(state, 'home_counts_loading', False) or getattr(state, 'home_counts_validation', None):
        return None
    rejected = getattr(state, 'home_counts_rejected', None)
    if rejected and rejected[0] == key and loop.time() < rejected[1]:
        return None
    state.home_counts_loading = True
    try:
        # A single GETRANGE cannot mix successive publications. The inclusive
        # end reads one extra byte to reject a truncated aggregate as a whole.
        async with asyncio.timeout_at(stop):
            raw = await store.getrange(f'rec:bandit:exploration:{run}:{model}', 0, MAX_BYTES)
            if loop.time() >= stop:
                raise TimeoutError
            if not raw:
                _warn(state, 'missing')
                return None
            expires = loop.time() + CACHE_SECONDS
            if _oversized(raw):
                state.home_counts_rejected = key, expires
                _warn(state, 'oversized')
                return None
            if len(raw) > INLINE_BYTES:
                # Each new replay second requires a fresh Redis read. Identical
                # bytes from the same source need no second JSON validation.
                if not cached or cached.raw != raw:
                    # One task per worker. Never wait on the large JSON decoder.
                    state.home_counts_validation = asyncio.create_task(
                        _prepare_large(state, raw, key, at, expires)
                    )
                    return None
                cutoff, counts = cached.cutoff, cached.items
            else:
                parsed = _validate(raw, key, at)
                if parsed is None:
                    _warn(state, 'invalid_or_stale')
                    return None
                cutoff, counts = parsed
            if loop.time() >= stop:
                raise TimeoutError
            state.home_counts_cache = _CachedCounts(key, expires, at, cutoff, counts,
                                                    raw if len(raw) > INLINE_BYTES else None)
            return counts
    except TimeoutError:
        _warn(state, 'timeout')
        return None
    except (RedisError, OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        _warn(state, 'read_error')
        return None
    finally:
        state.home_counts_loading = False
