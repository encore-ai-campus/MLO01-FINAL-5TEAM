"""Disposable local HTTP probe. Run via run_compatibility.ps1 -ApiImage IMAGE -LoadProbe."""
import asyncio
from contextlib import asynccontextmanager, redirect_stdout
from datetime import datetime, timezone
from http.client import HTTPConnection
from io import StringIO
import json
import os
import sys
from time import monotonic
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import redis.asyncio as redis
import test_compatibility as t
from load_probe import CLOCK, SUCCESS, Phase, classify, p95
from load_probe_fixture import prepare_recommendations

AT = '2019-11-03T00:01:00.000123Z'
BASE = {'recommendations': 6, 'conversion-predictions': 4, 'screen/reflection': 4, 'screen/coupon': 2}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def prediction_time(clock):
    # Only the conversion-prediction wire format requires exactly three decimal places.
    return datetime.fromisoformat(clock['replay_at']).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def check_local(case):
    case.assertEqual(os.environ['CONVERSION_TEST_DSN'], 'postgresql://postgres@pg/compat')
    case.assertEqual(os.environ['COMPAT_TEST_KAFKA'], 'kafka:9092')
    case.assertEqual(os.environ['REC_FEATURE_REDIS_URL'], 'redis://cache:6379')
    asyncio.get_running_loop().set_debug(False)


@asynccontextmanager
async def other_routes():
    # The second API shares the test database, broker and cache. It never seeds
    # sessions or changes the replay clock owned by the recommendation probe.
    worker = await asyncio.create_subprocess_exec(
        sys.executable, '-B', '-m', 'test_load_probe_local',
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(30):
            ready = await worker.stdout.readline()
        if not ready.startswith(b'READY '):
            raise RuntimeError('Secondary API failed to start')
        yield int(ready.split()[1])
    finally:
        worker.stdin.close()
        try:
            async with asyncio.timeout(15):
                await worker.wait()
        except TimeoutError:
            worker.kill()
            await worker.wait()
            raise
    if worker.returncode:
        raise RuntimeError('Secondary API did not stop cleanly')


@unittest.skipUnless(os.getenv('PROBE_PHASE_SECONDS'), 'Requires isolated load probe services')
class Local(t.ConversionCompatibility):
    async def asyncSetUp(self):
        check_local(self)
        await super().asyncSetUp()
        self.other_port = self.port
        if os.getenv('PROBE_SEPARATE_RECOMMENDATIONS') == '1':
            self.other_port = await self.enterAsyncContext(other_routes())
        self.cache = redis.Redis(host='cache', decode_responses=True, socket_timeout=1)
        self.addAsyncCleanup(self.cache.aclose)
        self.idle = {self.port: [], self.other_port: []}
        self.addCleanup(self.close_connections)
        await self.cache.hset('rec:redis:recovered', mapping=dict(
            redis_run_id=(await self.cache.info('server'))['run_id'],
            replay_run_id=self.run_id, checked_at=utc_now()))
        self.home = await prepare_recommendations(self, self.cache, AT)
        raw = 'web-' + str(uuid4())
        self.sid = 'web:' + str(uuid4())
        await self.cache.hset('rec:feat:current_session:' + raw, mapping=dict(
            session_id=self.sid, processed_position=f'{self.run_id}:0:1', last_accepted_at=AT, purchased='0'))
        self.screen = dict(raw_session_id=raw, pending=False,
                           last_action_position=dict(run_id=self.run_id, partition=0, offset=1))
        self.coupon = dict(self.screen, expected_session_id=self.sid, expected_writer_run_id=self.run_id)

    def close_connections(self):
        for pool in self.idle.values():
            for _, conn in pool:
                conn.close()
            pool.clear()

    async def send(self, path, body):
        # Each in-flight POST owns its connection. Never retry a failed POST.
        port = self.port if path == 'recommendations' else self.other_port
        pool = self.idle[port]
        while pool:
            returned, conn = pool.pop()
            if monotonic() - returned < 2:
                break
            conn.close()
        else:
            conn = HTTPConnection('127.0.0.1', port, timeout=10)

        task = asyncio.create_task(asyncio.to_thread(t.post_json, conn, path, body))
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            # Let the socket owner finish before closing it. Never put it back.
            def discard(finished):
                conn.close()
                if not finished.cancelled():
                    finished.exception()
            task.add_done_callback(discard)
            raise
        except Exception:
            conn.close()
            raise
        pool.append((monotonic(), conn))
        return result

    async def warmup(self):
        # Verify real Redis errors, a batch pause, then exactly one resumed request.
        probe = Phase(self.cache, self.run_id, self.send, wait_limit=.15)
        await self.cache.set(CLOCK, 'wrong-type')
        result = await probe.run({'recommendations': 1}, 1, lambda _, c: dict(self.home, **c))
        self.assertTrue(result['clock_blocked'])
        self.assertEqual((result['unsent'], result['requests']), (1, 0))
        await self.cache.rename(CLOCK, 'probe:wrong-type')
        await self.cache.hset(CLOCK, mapping=dict(status='waiting_daily_batch', replay_time_utc=AT,
                                                 replay_run_id=self.run_id))
        phase = Phase(self.cache, self.run_id, self.send)
        task = asyncio.create_task(phase.clock())
        await asyncio.sleep(.1)
        self.assertFalse(task.done())
        await self.cache.hset(CLOCK, 'status', 'replaying')
        home = await phase.request('recommendations', dict(self.home, **await task))
        self.assertFalse(home['is_fallback'], home.get('fallback_reason'))
        self.assertEqual(len(home['recommendations']), 10)
        self.assertEqual(home['screen_session_id'], f'load:home-{self.run_id}:1')
        self.assertEqual(home['recent_viewed_products'], ['2'])
        self.assertEqual(home['screen_writer_run_id'], self.run_id)

        # Only synthetic web predictions in this disposable DB can be claimed by a screen.
        event = 'web:' + str(uuid4())
        clock = await phase.clock()
        pred = dict(t.prediction_request(self.inputs, self.run_id, 1, '2'), source='web', user_id=None,
                    raw_session_id=self.screen['raw_session_id'], session_id=self.sid, event_id=event,
                    input_event_id=event, replay_clock_at=prediction_time(clock))
        result = await phase.request('conversion-predictions', pred)
        self.assertTrue(result['coupon_eligible'])
        ack = await phase.request('screen/reflection', dict(self.screen, **await phase.clock()))
        self.assertEqual((ack['status'], ack['can_check_coupon']), ('applied', True))

        async def claim():
            return await phase.request('screen/coupon', dict(self.coupon, **await phase.clock()))

        claims = await asyncio.gather(claim(), claim())
        self.assertEqual([c['prediction_id'] for c in claims if c['prediction_id']], [result['prediction_id']])
        self.assertEqual(phase.summary(1)['outcomes']['normal'], 5)

    async def stored(self, events):
        rows = await (await self.db.execute("""
            SELECT event_id, prediction_id, status, published_at FROM conversion.prediction
            WHERE replay_run_id=%s AND source='loadtest' AND event_id = ANY(%s)""",
            (self.run_id, events))).fetchall()
        return rows

    async def measure(self, name, factor):
        seconds = int(os.environ['PROBE_PHASE_SECONDS'])
        rates = {k: factor * v for k, v in BASE.items()}
        group = f'{name}-{self.run_id}'
        events = [f'load:{group}:{i+1}' for i in range(rates['conversion-predictions'] * seconds)]
        self.assertFalse(await self.stored(events))
        screens = {'recommendations': self.home, 'screen/reflection': self.screen, 'screen/coupon': self.coupon}
        sent = []

        def payload(path, clock):
            if path in screens:
                return dict(screens[path], **clock)
            event = events[len(sent)]
            sent.append(event)
            i, at = len(sent), prediction_time(clock)
            return dict(t.prediction_request(self.inputs, self.run_id, 1, '2'), source='loadtest',
                        raw_session_id=f'load-{group}-{i}', session_id=event, user_id=f'load-{group}-{i}',
                        sequence=i, event_id=event, input_event_id=event, feature_revision=f'{self.run_id}:0:{i}',
                        occurred_at=at, input_occurred_at=at, replay_clock_at=at, produced_at=utc_now())

        # One web coupon was consumed during warmup. All measured coupon reads must be empty.
        acknowledged = {}
        checks = dict(personalized=0, applied=0, empty_coupon=0)

        # Join by request ID. Histograms alone cannot exclude rejected or empty lists.
        server_times = {}
        list_ids = []
        metrics = self.app.state.serving_metrics
        record = metrics.observe_request

        def collect(route, status, elapsed, state):
            if route == '/internal/recommendations':
                stages = state.get('stage_seconds', {})
                server_times[state['request_id']] = {'api': elapsed, **stages}
            record(route, status, elapsed, state)

        async def observe(path, body):
            code, response = await self.send(path, body)
            outcome = classify(path, code, response)
            if path == 'recommendations' and outcome in SUCCESS and isinstance(response.get('request_id'), str):
                list_ids.append(response['request_id'])
            if outcome == 'normal':
                if path == 'recommendations':
                    if (len(response['recommendations']) == 10
                            and response.get('screen_session_id') == f'load:home-{self.run_id}:1'
                            and response.get('screen_writer_run_id') == self.run_id):
                        checks['personalized'] += 1
                elif path == 'screen/reflection':
                    if (response.get('status') == 'applied' and response.get('can_check_coupon')
                            and response.get('session_id') == self.sid and response.get('writer_run_id') == self.run_id):
                        checks['applied'] += 1
                elif path == 'screen/coupon':
                    checks['empty_coupon'] += int(response['prediction_id'] is None)
                else:
                    acknowledged[body['event_id']] = response['prediction_id']
            return code, response

        samples = []
        done = asyncio.Event()

        async def monitor():
            while not done.is_set():
                samples.append(await (await self.db.execute("""
                    SELECT count(*), current_setting('max_connections')::int
                    FROM pg_stat_activity WHERE backend_type='client backend'""")).fetchone())
                await asyncio.sleep(.05)

        # Let the HTTP client's 10 s socket timeout expire before the outer guard.
        phase = Phase(self.cache, self.run_id, observe, timeout=11)
        # Bracket only this phase in the disposable PostgreSQL server log.
        # A failed connection cannot report its own rejection through SQL.
        await self.db.execute("DO $$ BEGIN RAISE LOG 'probe-begin'; END $$")
        sampling = asyncio.create_task(monitor())
        started = utc_now()
        try:
            with patch.object(metrics, 'observe_request', collect):
                report = await phase.run(rates, seconds, payload, capacity=8)
            finished = utc_now()
        finally:
            done.set()
            await sampling
            await self.db.execute("DO $$ BEGIN RAISE LOG 'probe-end'; END $$")
        # Never publish a server percentile over a partial or duplicated sample.
        joined = set(list_ids).intersection(server_times)
        report['list_timings_matched'] = len(joined)
        timings = [server_times[key] for key in joined] if len(joined) == report['list_responses'] else []
        report['list_server_p95_ms'] = p95(row['api'] * 1000 for row in timings)
        report['list_stage_p95_ms'] = {
            key: p95(row[key] * 1000 for row in timings if key in row)
            for key in ('session', 'relations', 'candidate_inputs', 'ranking')
        }
        rows = await self.stored(sent)
        count, unique = len(rows), len(set(row[0] for row in rows))
        valid = sum(row[2] == 'ok' for row in rows)
        published = sum(row[3] is not None for row in rows)
        matched = sum(acknowledged.get(event) == pid for event, pid, *_ in rows)
        peak, limit = max(samples)
        report.update(phase=name, started_at=started, finished_at=finished, checks=checks,
                      stored=count, unique=unique, valid=valid, published=published, matched=matched,
                      stored_per_second=round(1000 * valid / report['elapsed_ms'], 3),
                      storage_percent=round(100 * valid / len(sent), 3) if sent else None,
                      connection_samples=len(samples), sampled_peak_clients=peak,
                      max_connections=limit, db_connection_rejections=None)
        print('PHASE ' + json.dumps(report), flush=True)
        return report

    async def test_mixed(self):
        await self.warmup()
        phases = [await self.measure(name, factor) for name, factor in (('base', 1), ('double', 2), ('return', 1))]
        settings = {k: int(os.environ[k]) for k in ('WEB_CONCURRENCY', 'REC_MAX_RECOMMENDATIONS_PER_POD',
                                                    'REC_MAX_PERSONALIZED_INFLIGHT', 'REC_RANK_CONCURRENCY')}
        print('RESULT ' + json.dumps(dict(environment='isolated-local-synthetic', route='loopback',
                                         api_processes=len(self.idle),
                                         separate_recommendations=self.port != self.other_port,
                                         ranking='fixture keep_rules', settings=settings, phases=phases,
                                         warmup=dict(personalized=10, coupon_claims=2, coupon_winners=1))),
              flush=True)
        # Keep the recovery phase and the PostgreSQL log boundaries even when
        # an earlier phase failed. The wrapper needs RESULT before a nonzero exit.
        for report in phases:
            with self.subTest(phase=report['phase']):
                seconds, rates = report['seconds'], report['target_rps']
                self.assertEqual(report['unsent'], 0)
                self.assertEqual(report['outcomes']['normal'], seconds * sum(rates.values()))
                self.assertEqual(report['list_timings_matched'], report['list_responses'])
                self.assertEqual(tuple(report[k] for k in ('stored', 'unique', 'valid', 'published', 'matched')),
                                 (seconds * rates['conversion-predictions'],) * 5)
                self.assertEqual(report['checks'], dict(personalized=seconds * rates['recommendations'],
                                                        applied=seconds * rates['screen/reflection'],
                                                        empty_coupon=seconds * rates['screen/coupon']))


class ProbeReportTests(unittest.IsolatedAsyncioTestCase):
    async def test_failure_is_reported_only_after_recovery_and_result(self):
        case = Local('test_mixed')
        case.idle, case.port, case.other_port = [1], 1, 1
        case.warmup = AsyncMock()
        settings = dict.fromkeys(('WEB_CONCURRENCY', 'REC_MAX_RECOMMENDATIONS_PER_POD',
                                  'REC_MAX_PERSONALIZED_INFLIGHT', 'REC_RANK_CONCURRENCY'), '1')

        async def measure(name, factor):
            rates = {key: rate * factor for key, rate in BASE.items()}
            rejected = int(name == 'base')
            n = rates['conversion-predictions']
            lists = rates['recommendations'] - rejected
            return dict(phase=name, seconds=1, target_rps=rates, unsent=0,
                        outcomes=dict(normal=sum(rates.values()) - rejected, rejected=rejected),
                        list_responses=lists, list_timings_matched=lists,
                        stored=n, unique=n, valid=n, published=n, matched=n,
                        checks=dict(personalized=lists, applied=rates['screen/reflection'],
                                    empty_coupon=rates['screen/coupon']))

        case.measure = measure
        output = StringIO()
        with patch.dict(os.environ, settings), redirect_stdout(output), self.assertRaises(AssertionError):
            await case.test_mixed()
        result = json.loads(output.getvalue().removeprefix('RESULT '))
        self.assertEqual([p['phase'] for p in result['phases']], ['base', 'double', 'return'])
        self.assertEqual(result['phases'][0]['outcomes'], dict(normal=15, rejected=1))


if __name__ == '__main__':
    class OtherRoutes(t.ConversionCompatibility):
        async def asyncSetUp(self):
            check_local(self)
            self.assertEqual(os.environ.get('PROBE_SEPARATE_RECOMMENDATIONS'), '1')
            await super().asyncSetUp()

        async def serve(self):
            cache = redis.Redis(host='cache', decode_responses=True, socket_timeout=1)
            self.addAsyncCleanup(cache.aclose)
            self.app.state.online_stores = {0: cache}
            print('READY', self.port, flush=True)
            await asyncio.to_thread(sys.stdin.readline)

    unittest.main(defaultTest='OtherRoutes.serve')
