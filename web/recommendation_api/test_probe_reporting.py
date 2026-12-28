from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock

from load_probe import Phase


class ReportingTests(IsolatedAsyncioTestCase):
    async def test_intent_requires_matching_page_and_reason(self):
        phase = Phase(None, 'test', AsyncMock())
        home = dict(page='home', popular_only=True, request_purpose='home_popular')
        popular = dict(is_fallback=True, recommendations=['1'], fallback_reason='screen_requested_popular')
        phase.send.return_value = (200, popular)
        for request in (home, dict(page='list', popular_only=True), dict(page='home')):
            await phase.request('recommendations', request)
        phase.send.return_value = (200, dict(popular, fallback_reason='redis_timeout'))
        await phase.request('recommendations', home)
        report = phase.summary(1)
        self.assertEqual(report['outcomes']['fallback'], 2)
        self.assertEqual(report['intentional_popular'], 2)
        self.assertEqual(report['raw_fallback_lists'], 4)
        self.assertEqual(report['list_responses'], 4)

    async def test_empty_personalized_home_is_success_without_list_latency(self):
        body = dict(status='ok', is_fallback=False, recommendations=[], recommendation_basis='personalized')
        phase = Phase(None, 'test', AsyncMock(return_value=(200, body)))
        await phase.request('recommendations', dict(page='home'))
        await phase.request('recommendations', dict(page='list', popular_only=True))
        report = phase.summary(1)
        self.assertEqual(report['outcomes']['normal'], 1)
        self.assertEqual(report['outcomes']['error'], 1)
        self.assertEqual(report['list_responses'], 0)
        self.assertIsNone(report['list_p95_ms'])

    async def test_failure_rate_includes_timeouts_and_excludes_unsent(self):
        phase = Phase(None, 'test', None)
        self.assertIsNone(phase.summary(1)['failure_percent'])
        phase.rows = [('recommendations', kind, 1) for kind in
                      ('normal', 'fallback', 'rejected', 'error', 'timeout')]
        self.assertEqual(phase.summary(1)['failure_percent'], 60)
