"""Paced API probes. Use one Phase for a single route to the service and one load level.

The sender takes (endpoint, payload) and returns (status_code, decoded_json).
Never reuse a phase across local, cluster or Cloudflare measurements.
"""
import asyncio
from collections import Counter
from datetime import datetime, timedelta
from http.client import HTTPException
from math import ceil
from time import perf_counter

from redis.exceptions import RedisError

CLOCK = 'rec:clock:current'
RECOMMENDATIONS = ('recommendations', 'recommendations/detail')
SUCCESS = ('normal', 'fallback')
OUTCOMES = ('normal', 'fallback', 'rejected', 'error', 'timeout')


async def read_clock(cache, run_id):
    try:
        row = await cache.hgetall(CLOCK)
        if row.get('status') not in ('replaying', 'operator_paused'):
            return None
        if row.get('replay_run_id') != run_id or not isinstance(run_id, str) or not run_id.strip():
            return None
        at = datetime.fromisoformat(row['replay_time_utc'])
        if at.utcoffset() != timedelta(0):
            return None
        # A truncated time can place a feature published at this instant in the future.
        precision = 'microseconds' if at.microsecond % 1000 else 'milliseconds'
        return dict(replay_status=row['status'], replay_run_id=run_id,
                    replay_at=at.isoformat(timespec=precision).replace('+00:00', 'Z'))
    except (RedisError, UnicodeError, OSError, TypeError, KeyError, ValueError, OverflowError):
        return None


def classify(path, code, body):
    if not isinstance(body, dict):
        return 'error'
    if path in RECOMMENDATIONS and code == 503 and body.get('detail') == 'Recommendation capacity exceeded':
        return 'rejected'
    if code != 200:
        return 'error'
    if path in RECOMMENDATIONS:
        if body.get('status') == 'unavailable':
            return 'error'
        items = body.get('recommendations')
        if not isinstance(items, list) or not items or type(body.get('is_fallback')) is not bool:
            return 'error'
        return 'fallback' if body['is_fallback'] else 'normal'
    if path == 'conversion-predictions':
        ok = body.get('status') == 'ok' and body.get('prediction_id')
    elif path == 'screen/reflection':
        ok = body.get('status') in ('applied', 'pending', 'no_session')
    elif path == 'screen/coupon':
        value = body.get('prediction_id')
        ok = ('prediction_id' in body and 'status' not in body
              and (value is None or isinstance(value, str) and bool(value)))
    else:
        ok = False
    return 'normal' if ok else 'error'


def _observed_outcome(path, request, code, answer):
    outcome = classify(path, code, answer)
    if path != 'recommendations' or code != 200 or not isinstance(answer, dict):
        return outcome
    page = request.get('page')
    if (outcome == 'fallback' and answer.get('fallback_reason') == 'screen_requested_popular'
            and request.get('popular_only') is True
            and (page == 'list' or (page == 'home' and request.get('request_purpose') == 'home_popular'))):
        return 'popular'
    if (page == 'home' and not request.get('popular_only') and answer.get('status') == 'ok'
            and answer.get('is_fallback') is False and answer.get('recommendation_basis') == 'personalized'
            and answer.get('recommendations') == []):
        return 'empty_home'
    return outcome


def _indicators(rows):
    kinds = Counter(kind for _, kind, _ in rows)
    failures = sum(kinds[k] for k in ('rejected', 'error', 'timeout'))
    return dict(intentional_popular=kinds['popular'], empty_personalized_home=kinds['empty_home'],
                raw_fallback_lists=kinds['fallback'] + kinds['popular'],
                failure_percent=round(failures * 100 / len(rows), 3) if rows else None)


def p95(values):
    times = sorted(values)
    return round(times[ceil(len(times) * .95) - 1], 3) if times else None


def schedule(rates, seconds):
    if type(seconds) is not int or seconds <= 0 or not rates or not any(rates.values()):
        raise ValueError("Expected positive duration and at least one request")
    if any(type(rate) is not int or rate < 0 for rate in rates.values()):
        raise ValueError("Rates must be non-negative integers")
    # Spread each path evenly over the second. Repeat only this small window.
    window = sorted((i / rate, path) for path, rate in rates.items() for i in range(rate))
    for second in range(seconds):
        for offset, path in window:
            yield second + offset, path


class Phase:
    def __init__(self, cache, run_id, send, *, timeout=5.5, wait_limit=5):
        self.cache, self.run_id, self.send = cache, run_id, send
        self.timeout, self.wait_limit = timeout, wait_limit
        self.rows = []
        self.waits = 0

    async def clock(self):
        async with asyncio.timeout(self.wait_limit):
            while (snapshot := await read_clock(self.cache, self.run_id)) is None:
                self.waits += 1
                await asyncio.sleep(.05)
        return snapshot

    async def request(self, path, body):
        start = perf_counter()
        try:
            async with asyncio.timeout(self.timeout):
                code, answer = await self.send(path, body)
            outcome = _observed_outcome(path, body, code, answer)
        except TimeoutError:
            outcome, answer = 'timeout', None
        except (OSError, HTTPException, ValueError):
            outcome, answer = 'error', None
        self.rows.append((path, outcome, (perf_counter() - start) * 1000))
        return answer

    async def run(self, rates, seconds, payload, *, capacity=64):
        """payload(path, clock) builds a fresh request. Wait before issuing, never queue stale clocks."""
        if self.rows or capacity < 1:
            raise ValueError('Use a fresh phase and a positive capacity')
        start = perf_counter()
        pending = set()
        paused = 0
        blocked = False
        async with asyncio.TaskGroup() as group:
            for offset, path in schedule(rates, seconds):
                await asyncio.sleep(max(0, start + offset + paused - perf_counter()))
                if len(pending) >= capacity:
                    await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                before, retries = perf_counter(), self.waits
                try:
                    snapshot = await self.clock()
                except TimeoutError:
                    blocked = True
                    paused += perf_counter() - before
                    break
                if self.waits != retries:
                    # Shift all later slots by the interruption, avoiding a burst on resume.
                    paused += perf_counter() - before
                task = group.create_task(self.request(path, payload(path, snapshot)))
                pending.add(task)
                task.add_done_callback(pending.discard)
            if not blocked:
                await asyncio.sleep(max(0, start + seconds + paused - perf_counter()))
            sending = perf_counter() - start
        elapsed = perf_counter() - start
        result = self.summary(elapsed, sending)
        result.update(target_rps=rates, seconds=seconds, unsent=sum(rates.values()) * seconds - len(self.rows),
                      clock_blocked=blocked, clock_retries=self.waits, clock_wait_ms=round(paused * 1000),
                      sent_per_second=round(len(self.rows) / sending, 3))
        return result

    def summary(self, elapsed, sending=None):
        def counts(rows):
            total = Counter(kind for _, kind, _ in rows)
            total['normal'] += total['popular'] + total['empty_home']
            return {kind: total[kind] for kind in OUTCOMES}

        def rates(rows):
            return {k: round(v * 100 / len(rows), 3) if rows else None for k, v in counts(rows).items()}

        def throughput(rows):
            successes = [ms for _, kind, ms in rows if kind in (*SUCCESS, 'popular', 'empty_home')]
            return dict(sent_per_second=round(len(rows) / (sending or elapsed), 3),
                        successful_per_second=round(len(successes) / elapsed, 3),
                        success_p95_ms=p95(successes))

        lists = [r for r in self.rows if r[0] in RECOMMENDATIONS]
        routes = {p: [r for r in self.rows if r[0] == p] for p in sorted(set(r[0] for r in self.rows))}
        times = [ms for _, kind, ms in lists if kind in (*SUCCESS, 'popular')]
        # Completed includes final failures and client timeouts. Only normal and fallback are successes.
        return dict(**_indicators(self.rows), requests=len(self.rows), outcomes=counts(self.rows), percent_all=rates(self.rows),
                    by_route={p: counts(rows) for p, rows in routes.items()},
                    route_stats={p: throughput(rows) for p, rows in routes.items()},
                    percent_recommendations=rates(lists), list_p95_ms=p95(times), list_responses=len(times),
                    rejected_p95_ms=p95(ms for _, kind, ms in lists if kind == 'rejected'),
                    elapsed_ms=round(elapsed * 1000, 3), completed_per_second=round(len(self.rows) / elapsed, 3),
                    successful_per_second=throughput(self.rows)['successful_per_second'])
