import unittest
from unittest.mock import AsyncMock

from load_probe import CLOCK, Phase, classify, read_clock, schedule

GOOD = dict(status='replaying', replay_run_id='run', replay_time_utc='2019-11-03T00:01:00Z')


class ProbeTests(unittest.IsolatedAsyncioTestCase):
    def test_categories(self):
        payload = dict(recommendations=['2'], is_fallback=True)
        self.assertEqual(classify('recommendations', 200, payload), 'fallback')
        self.assertEqual(classify('recommendations', 200, dict(payload, recommendations=[])), 'error')
        overload = dict(detail='Recommendation capacity exceeded')
        self.assertEqual(classify('recommendations', 503, overload), 'rejected')
        self.assertEqual(classify('recommendations/detail', 503, overload), 'rejected')
        self.assertEqual(classify('recommendations/detail', 200, dict(status='unavailable')), 'error')
        self.assertEqual(classify('recommendations', 503, {}), 'error')
        self.assertEqual(classify('screen/coupon', 503, overload), 'error')
        self.assertEqual(classify('screen/coupon', 200, dict(prediction_id=None)), 'normal')
        self.assertEqual(classify('screen/reflection', 200, dict(status='unavailable')), 'error')
        self.assertEqual(classify('conversion-predictions', 200, dict(status='invalid_input')), 'error')

    def test_summary(self):
        phase = Phase(None, 'run', None)
        self.assertIsNone(phase.summary(1)['list_p95_ms'])
        phase.rows = [('recommendations', 'normal', i) for i in range(1, 20)]
        phase.rows += [('recommendations', 'fallback', 1), ('recommendations', 'rejected', 300),
                       ('recommendations', 'timeout', 400), ('screen/coupon', 'normal', 500),
                       ('recommendations', 'error', 900)]
        report = phase.summary(2)
        self.assertEqual(report['list_p95_ms'], 18)
        self.assertEqual(report['list_responses'], 20)
        self.assertEqual(report['percent_all']['fallback'], 4.167)
        self.assertEqual(report['percent_recommendations']['fallback'], 4.348)
        self.assertEqual(report['completed_per_second'], 12)
        self.assertEqual(report['successful_per_second'], 10.5)
        self.assertEqual(report['route_stats']['recommendations']['successful_per_second'], 10)
        self.assertEqual(report['rejected_p95_ms'], 300)

    def test_schedule(self):
        self.assertEqual(list(schedule({'a': 2, 'b': 1}, 2)),
                         [(0, 'a'), (0, 'b'), (.5, 'a'), (1, 'a'), (1, 'b'), (1.5, 'a')])
        for rates in [{}, {'a': 0}, {'a': -1}, {'a': 1.5}]:
            with self.assertRaises(ValueError):
                list(schedule(rates, 1))

    async def test_clock(self):
        cache = AsyncMock()
        for bad in [dict(status='waiting_daily_batch'), dict(status='no_replay'), dict(replay_run_id='other'),
                    dict(replay_time_utc='bad'), dict(replay_time_utc='2026-12-18T00:00:00')]:
            cache.hgetall.return_value = dict(GOOD, **bad)
            self.assertIsNone(await read_clock(cache, 'run'))
        cache.hgetall.return_value = dict(GOOD, status='operator_paused')
        self.assertEqual((await read_clock(cache, 'run'))['replay_status'], 'operator_paused')
        cache.hgetall.assert_called_with(CLOCK)

    async def test_clock_preserves_the_feature_publication_instant(self):
        cache = AsyncMock()
        for suffix in ('.001', '.001001', '.999999'):
            at = f'2019-11-03T00:01:00{suffix}Z'
            cache.hgetall.return_value = dict(GOOD, replay_time_utc=at)
            self.assertEqual((await read_clock(cache, 'run'))['replay_at'], at)
        cache.hgetall.return_value = dict(GOOD, replay_run_id=' ')
        self.assertIsNone(await read_clock(cache, ' '))

    async def test_pause_and_http_timeout(self):
        cache = AsyncMock()
        cache.hgetall.side_effect = [GOOD, OSError(), dict(GOOD, status='waiting_daily_batch'),
                                     dict(GOOD, replay_time_utc='2019-11-03T00:02:00Z')]
        send = AsyncMock(side_effect=[(200, dict(recommendations=['2'], is_fallback=False)), TimeoutError()])
        report = await Phase(cache, 'run', send).run({'recommendations': 2}, 1, lambda _, clock: clock)
        self.assertEqual(cache.hgetall.await_count, 4)
        self.assertEqual(send.await_count, 2)
        self.assertEqual(send.await_args.args[1]['replay_at'], '2019-11-03T00:02:00.000Z')
        self.assertEqual((report['clock_retries'], report['outcomes']['timeout']), (2, 1))
        self.assertGreaterEqual(report['clock_wait_ms'], 95)

    async def test_unavailable_clock_never_sends(self):
        cache, send = AsyncMock(), AsyncMock()
        cache.hgetall.return_value = {}
        phase = Phase(cache, 'run', send, wait_limit=.02)
        report = await phase.run({'recommendations': 10}, 1, lambda _, clock: clock)
        send.assert_not_awaited()
        self.assertEqual((report['unsent'], report['requests'], report['outcomes']['timeout']), (10, 0, 0))
