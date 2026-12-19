"""Only a timely, validated slot aggregate may reach the online ranker."""

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from redis.exceptions import RedisError

import home_exploration
import main


class HomeCountsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.at = datetime(2019, 11, 1, 2, 1, tzinfo=timezone.utc)
        self.row = dict(run='demo', model='m1', slot=10, cutoff=self.at.isoformat(),
                        items={'11': [9, 4], '12': [1, 0]})
        self.store = SimpleNamespace(getrange=AsyncMock(return_value=json.dumps(self.row)))
        self.state = SimpleNamespace(
            online_stores={0: self.store}, relation_pool=None, fallback_refresh=SimpleNamespace(read_object=None),
            rank_executor=SimpleNamespace(min_rank_budget=.01, run=AsyncMock(return_value={
                'ranking_mode': 'rules', 'recommendations': ['11'],
            })),
        )
        self.bundle = SimpleNamespace(version=SimpleNamespace(rec_model_version='m1'))
        self.snapshot = dict(page='home', replay_run_id='demo', replay_at=self.at)

    async def read(self, seconds=1):
        return await home_exploration.read_exploration_counts(
            self.state, self.bundle, self.snapshot, asyncio.get_running_loop().time() + seconds,
        )

    # Debug-mode stack collection on bind mounts can exceed 10 ms. Keep the
    # production deadline for the separate timeout and admission tests.
    @patch.object(home_exploration, 'CACHE_SECONDS', 0)
    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_pinned_key_clock_and_boundary(self):
        for age in (0, 60, 120):
            cutoff = (self.at - timedelta(seconds=age)).astimezone(timezone(timedelta(hours=9)))
            self.store.getrange.return_value = json.dumps({**self.row, 'cutoff': cutoff.isoformat()})
            self.assertEqual(await self.read(), self.row['items'])
            self.store.getrange.assert_awaited_with('rec:bandit:exploration:demo:m1', 0, home_exploration.MAX_BYTES)

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_cumulative_snapshot_over_64_kib_is_validated_as_a_whole(self):
        items = {str(pid): [2, 1] for pid in range(1000000, 1005000)}
        raw = json.dumps({**self.row, 'items': items}, separators=(',', ':'))
        self.assertGreater(len(raw), 64 * 1024)
        self.store.getrange.return_value = raw
        self.assertIsNone(await self.read())
        await self.state.home_counts_validation
        self.assertEqual(await self.read(), items)
        self.store.getrange.assert_awaited_once()
        self.snapshot['replay_at'] += timedelta(seconds=1)
        self.assertEqual(await self.read(), items)
        self.assertEqual(self.store.getrange.await_count, 2)
        self.snapshot['replay_at'] += timedelta(seconds=1)
        items['1004999'] = [0, 1]
        self.store.getrange.return_value = json.dumps({**self.row, 'items': items})
        with self.assertLogs(home_exploration.logger, 'WARNING') as logs:
            self.assertIsNone(await self.read())
            await self.state.home_counts_validation
            self.assertIsNone(await self.read())
        self.assertIn('invalid_or_stale', logs.output[0])

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_large_snapshot_needs_fresh_matching_bytes_and_source(self):
        def data():
            return json.dumps(self.row).ljust(home_exploration.INLINE_BYTES + 1)

        for shown in (9, 10, 11):
            self.row['items']['11'][0] = shown
            self.store.getrange.return_value = data()
            self.assertIsNone(await self.read())
            await self.state.home_counts_validation
            self.assertEqual(await self.read(), self.row['items'])
            self.snapshot['replay_at'] += timedelta(seconds=1)
        self.snapshot['redis_run_id'] = 'restart'
        self.assertIsNone(await self.read())
        await self.state.home_counts_validation
        self.assertEqual(await self.read(), self.row['items'])
        self.snapshot['replay_at'] -= timedelta(seconds=1)
        self.assertIsNone(await self.read())
        await self.state.home_counts_validation
        self.snapshot['replay_at'] = self.at + timedelta(seconds=121)
        self.assertIsNone(await self.read())
        await self.state.home_counts_validation
        self.assertIsNone(await self.read())

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_limit_warns_once_skips_repeat_reads_and_recovers(self):
        raw = json.dumps(self.row).ljust(home_exploration.MAX_BYTES)
        self.store.getrange.return_value = raw
        self.assertIsNone(await self.read())
        await self.state.home_counts_validation
        self.assertEqual(await self.read(), self.row['items'])
        self.store.getrange.return_value = raw + ' '
        with self.assertLogs(home_exploration.logger, 'WARNING') as logs:
            for _ in range(2):
                self.snapshot['replay_at'] += timedelta(seconds=1)
                self.assertIsNone(await self.read())
                self.assertIsNone(await self.read())
        self.assertEqual(self.store.getrange.await_count, 3)
        self.assertEqual(len(logs.output), 1)
        self.assertIn('reason=oversized', logs.output[0])
        self.snapshot['replay_at'] += timedelta(seconds=1)
        self.store.getrange.return_value = json.dumps(self.row)
        self.assertEqual(await self.read(), self.row['items'])

    async def test_slow_validation_never_queues_and_only_warms_same_clock_cache(self):
        self.store.getrange.return_value = json.dumps(self.row).ljust(home_exploration.INLINE_BYTES + 1)
        release = Event()
        parse = home_exploration._counts

        def delayed(*args):
            release.wait(2)
            return parse(*args)

        with patch.object(home_exploration, '_counts', delayed):
            try:
                self.assertIsNone(await self.read())
                self.assertIsNone(await self.read())
                pending = self.state.home_counts_validation
                await asyncio.sleep(0)
                self.assertFalse(pending.done())
            finally:
                release.set()
            await asyncio.wait_for(pending, 1)
            self.assertEqual(await self.read(), self.row['items'])
            self.store.getrange.assert_awaited_once()
        self.snapshot['replay_at'] += timedelta(seconds=1)
        self.store.getrange.return_value = None
        self.assertIsNone(await self.read())

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_reuse_only_before_expiry_for_same_source_and_clock(self):
        for field, changed in (('replay_run_id', 'next'), ('replay_at', self.at - timedelta(seconds=1)),
                               ('redis_run_id', 'restarted'), ('model', 'm2'), ('expire', None)):
            with self.subTest(field=field):
                self.state.home_counts_cache = None
                self.snapshot.update(replay_run_id='demo', replay_at=self.at, redis_run_id='first')
                self.bundle.version.rec_model_version = 'm1'
                self.store.getrange.return_value = json.dumps(self.row)
                self.assertEqual(await self.read(), self.row['items'])
                self.store.getrange.return_value = None
                self.assertEqual(await self.read(), self.row['items'])
                if field == 'expire':
                    self.state.home_counts_cache.expires = 0
                elif field == 'model':
                    self.bundle.version.rec_model_version = changed
                else:
                    self.snapshot[field] = changed
                self.assertIsNone(await self.read())

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_advancing_replay_shares_counts_until_next_second_or_rewind(self):
        for boundary in (999998, 1000000):
            with self.subTest(microseconds=boundary):
                self.store.getrange.reset_mock()
                self.state.home_counts_cache = None
                self.store.getrange.return_value = json.dumps(self.row)
                for elapsed in (0, 1, 500000, 999999):
                    self.snapshot['replay_at'] = self.at + timedelta(microseconds=elapsed)
                    self.assertEqual(await self.read(), self.row['items'])
                self.store.getrange.assert_awaited_once()
                self.store.getrange.return_value = None
                self.snapshot['replay_at'] = self.at + timedelta(microseconds=boundary)
                self.assertIsNone(await self.read())
                self.assertEqual(self.store.getrange.await_count, 2)

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_hit_cannot_extend_aggregate_age_past_120_seconds(self):
        self.snapshot['replay_at'] = self.at + timedelta(seconds=120)
        self.assertEqual(await self.read(), self.row['items'])
        self.snapshot['replay_at'] += timedelta(microseconds=1)
        self.assertIsNone(await self.read())
        self.assertEqual(self.store.getrange.await_count, 2)

    async def test_concurrent_requests_do_not_queue_behind_refresh(self):
        entered = asyncio.Event()
        release = asyncio.Event()

        async def refresh(*args):
            entered.set()
            await release.wait()
            return json.dumps(self.row)

        self.store.getrange.side_effect = refresh
        with patch.object(home_exploration, 'READ_BUDGET', .5):
            first = asyncio.create_task(self.read())
            await asyncio.wait_for(entered.wait(), 1)
            self.assertIsNone(await self.read())
            release.set()
            self.assertEqual(await first, self.row['items'])
            self.assertEqual(await self.read(), self.row['items'])
            self.store.getrange.assert_awaited_once()

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_empty_snapshot_reaches_ranker_and_is_replaced_at_next_cutoff(self):
        self.store.getrange.return_value = json.dumps({**self.row, 'items': {}})
        self.assertEqual(await self.personalized('1'), {})
        self.assertEqual(await self.read(), {})
        self.store.getrange.assert_awaited_once()
        self.snapshot['replay_at'] += timedelta(seconds=60)
        self.store.getrange.return_value = json.dumps({
            **self.row, 'cutoff': self.snapshot['replay_at'].isoformat(), 'items': {'11': [1, 0]},
        })
        self.assertEqual(await self.personalized('1'), {'11': [1, 0]})

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_invalid_or_mixed_aggregate_is_discarded_as_a_whole(self):
        bad = [
            {'slot': None}, {'slot': 9}, {'slot': 10.0}, {'model': 'm2'}, {'run': 'other'},
            {'cutoff': None}, {'cutoff': '2019-11-01T02:01:00'}, {'cutoff': 'bad'},
            {'cutoff': (self.at + timedelta(microseconds=1)).isoformat()},
            {'cutoff': (self.at - timedelta(seconds=120, microseconds=1)).isoformat()},
            {'items': None}, {'items': []}, {'items': {}, 'slot': 9}, {'items': {}, 'run': 'other'},
        ]
        bad.extend({'items': {'11': [9, 4], key: [1, 0]}}
                   for key in ('0', '01', '-1', 'Ⅲ', '１２', str(2**63)))
        bad.extend({'items': {'11': [9, 4], '12': pair}} for pair in (
            [0, 1], [1, -1], [1, True], [True, 0], [2.0, 1], [1], [2**63, 1], None,
        ))
        for override in bad:
            with self.subTest(override=override):
                self.store.getrange.return_value = json.dumps({**self.row, **override})
                self.assertIsNone(await self.read())
        missing_items = json.dumps({k: v for k, v in self.row.items() if k != 'items'})
        for raw in ('', None, '[', '[]', '{}', missing_items, b'\xff', json.dumps(self.row) + ' ' * home_exploration.MAX_BYTES):
            self.store.getrange.return_value = raw
            self.assertIsNone(await self.read())

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_ambiguous_counts_never_start_a_draw(self):
        for raw in (
            json.dumps(self.row)[:-1] + ', "items": {}}',
            json.dumps(self.row).replace('"11":', '"11": [0, 1], "11":'),
        ):
            with self.subTest(raw=raw):
                self.state.home_counts_cache = None
                self.store.getrange.return_value = raw
                self.assertIsNone(await self.read())

    async def test_scope_must_be_publishable_by_the_aggregate_writer(self):
        for run, model in ((' ', 'm1'), ('demo', ' '), ('demo:other', 'm1'), ('demo', 'a:b')):
            self.snapshot['replay_run_id'] = run
            self.bundle.version.rec_model_version = model
            with self.subTest(run=run, model=model):
                self.assertIsNone(await self.read())
        self.store.getrange.assert_not_awaited()

    async def test_skip_live_or_insufficient_rank_budget(self):
        self.assertIsNone(await self.read(.01))
        self.snapshot['replay_run_id'] = None
        self.assertIsNone(await self.read())
        self.store.getrange.assert_not_awaited()

    async def test_timeout_and_failure_are_optional_but_cancellation_propagates(self):
        async def stall(*args):
            await asyncio.sleep(1)
            self.fail("The Redis read should have timed out.")

        for failure in (stall, RedisError(), ConnectionError()):
            self.store.getrange.side_effect = failure
            self.assertIsNone(await self.read())
        self.store.getrange.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.read()

    async def personalized(self, enabled, web_enabled='1', **overrides):
        headers = {} if web_enabled is None else {'X-Home-Exploration': web_enabled}
        request = SimpleNamespace(app=SimpleNamespace(state=self.state), state=SimpleNamespace(request_id='q'),
                                  headers=headers)
        payload = {**dict(source='web', page='home', raw_session_id='web-demo'), **overrides}
        # Neither extras in the request nor an unrelated feature may inject counts.
        snapshot = {**self.snapshot, 'exploration_counts': {'999': [2, 2]}}
        with patch.dict(os.environ, REC_HOME_EXPLORATION_ENABLED=enabled), patch.object(
                main, 'read_neighbors_async', AsyncMock(return_value={})):
            response = await main._personalized(
                request, self.bundle, payload, asyncio.get_running_loop().time() + 1, None,
                read=AsyncMock(return_value=snapshot), interests=lambda row: [], rank=None,
            )
        self.assertFalse(response['is_fallback'])
        return self.state.rank_executor.run.await_args.args[4].get('exploration_counts')

    @patch.object(home_exploration, 'READ_BUDGET', .5)
    async def test_only_full_web_home_requests_can_read_counts(self):
        self.assertIsNone(await self.personalized('0'))
        for signal in (None, '0', 'true', '1, 0'):
            with self.subTest(signal=signal):
                self.assertIsNone(await self.personalized('1', signal, **{'X-Home-Exploration': '1'}))
        for override in ({'source': 'replay'}, {'source': 'loadtest'}, {'page': 'list'}, {'page': 'detail'},
                         {'raw_session_id': None}, {'limit': 9}, {'excluded_ids': [22]}):
            self.assertIsNone(await self.personalized('1', **override))
        self.store.getrange.assert_not_awaited()
        self.assertEqual(await self.personalized('1', exploration_counts={'999': [3, 0]}), self.row['items'])
        self.state.home_counts_cache = None
        self.store.getrange.side_effect = RedisError()
        self.assertIsNone(await self.personalized('1'))
