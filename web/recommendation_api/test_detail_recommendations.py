"""#211: product-neighbor reads must not depend on a newly viewed session.

Optional DETAIL_TEST_DSN and DETAIL_TEST_REDIS_URL point at disposable stores.
The Redis URL must use DB 0 on its own server because recovery uses that contract.
"""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import detail_recommendations as detail
from online_features import OnlineFeatureReadError
from serving_tasks import FallbackReason
from test_overload_protection import call_asgi, make_bundle
import main


AT = datetime(2019, 11, 3, 14, 20, 2, tzinfo=timezone.utc)


async def request_detail(app, payload, **kwargs):
    async def route(scope, receive, send):
        scope['path'] = '/internal/recommendations/detail'
        scope['raw_path'] = b'/internal/recommendations/detail'
        return await app(scope, receive, send)
    return await call_asgi(route, payload, **kwargs)


def catalog_card(product, *, code='electronics.smartphone', price=50.25):
    return {'item_id': str(product), 'category_code': code, 'category_id': '7',
            'category': code, 'brand': 'fixture', 'price': price}


class PurchaseStore:
    """Only the external Redis hash/transaction boundary is replaced in unit cases."""
    def __init__(self):
        self.hashes = {}
        self.failure = None

    @asynccontextmanager
    async def pipeline(self, transaction):
        self_test = self
        class Pipeline:
            def __init__(self):
                self.keys = []

            def hgetall(self, key):
                self.keys.append(key)
                return self

            async def execute(self):
                if self_test.failure:
                    raise self_test.failure
                return [dict(self_test.hashes.get(key, {})) for key in self.keys]
        yield Pipeline()


class DetailRecommendationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.store = PurchaseStore()
        self.bundle = make_bundle('detail')
        self.raw = 'web-' + str(uuid4())
        self.payload = {'page': 'detail', 'source': 'web', 'raw_session_id': self.raw,
                        'current_product_id': 10, 'replay_status': 'replaying',
                        'replay_run_id': 'detail-run', 'replay_at': AT.isoformat(),
                        'pending': True, 'last_action_position': None}
        self.browser_key = f'rec:feat:browser:{self.raw}:purchased'
        self.neighbors = self.enterContext(patch.object(
            detail, 'read_neighbors_async', AsyncMock(return_value={10: [(13, .9), (11, .8)]})))
        self.catalog = self.enterContext(patch.object(
            detail, '_catalog', AsyncMock(return_value={pid: catalog_card(pid) for pid in range(10, 17)})))
        self.recovery = AsyncMock(return_value='redis-a')

        async def verified(store, keys, *, replay_run_id):
            identity = await self.recovery()
            async with store.pipeline(transaction=True) as pipe:
                for key in keys:
                    pipe.hgetall(key)
                return identity, await pipe.execute()

        self.enterContext(patch.object(detail, 'read_verified_hashes', verified))
        self.enterContext(patch.object(main, 'internal_token', b'fixture-token'))
        self.enterContext(patch.dict(os.environ, {'REC_REQUEST_TIMEOUT_S': '2', 'REC_RELATION_CACHE_TTL_S': '0'}))

        @asynccontextmanager
        async def resources(app):
            app.state.online_stores = {0: self.store, 1: self.store}
            app.state.request_bundles = SimpleNamespace(pin=lambda: self.bundle)
            app.state.relation_pool = object()
            app.state.read_session_inputs = AsyncMock(side_effect=AssertionError('Must not read a session'))
            app.state.rank_recommendations = lambda *_: self.fail('Must not run session ranking')
            yield
        self.app = main.create_app(resources)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))

    async def result(self, **changes):
        status, _, body, _ = await request_detail(self.app, {**self.payload, **changes})
        self.assertEqual(status, 200, body)
        return body

    def purchase_hash(self, products, **extra):
        return {'items': json.dumps(products), 'last_positions': '{}', **extra}

    async def test_pending_view_without_session_uses_current_product_neighbor_order(self):
        body = await self.result(popular_only=True, limit=2)
        self.assertEqual(body['recommendations'], ['13', '11'])
        self.assertEqual([row['rank'] for row in body['items']], [1, 2])
        self.assertEqual(body['ranking_mode'], 'item_neighbors')
        self.assertFalse(body['is_fallback'])
        self.assertEqual(self.neighbors.await_args.args[2], [10])
        self.app.state.read_session_inputs.assert_not_awaited()

    async def test_saturated_personalization_skips_detail_reads_and_preserves_exclusions(self):
        executor = self.app.state.rank_executor
        with patch.object(executor, 'max_personalized_inflight', 1), executor.admission():
            result = await self.result()
            self.assertEqual(result['fallback_reason'], 'overloaded')
            self.assertEqual(result['status'], 'unavailable')
            self.assertEqual(result['recommendations'], [])
            self.neighbors.assert_not_awaited()
            self.recovery.assert_not_awaited()
        self.assertFalse((await self.result())['is_fallback'])

    async def test_other_anchor_changes_neighbors_without_changing_browser_context(self):
        self.neighbors.return_value = {12: [(16, .8)]}
        body = await self.result(current_product_id=12)
        self.assertEqual(body['recommendations'], ['16'])
        self.assertEqual(self.neighbors.await_args.args[2], [12])

    async def test_browser_user_explicit_and_self_exclusions_preserve_valid_order(self):
        self.neighbors.return_value = {10: [(10, 1), (11, .9), (12, .8), (13, .7), (14, .6), (14, .5), (15, .4)]}
        self.store.hashes[self.browser_key] = self.purchase_hash({
            '11': AT.isoformat(), '14': (AT - timedelta(days=30)).isoformat(),
            '15': (AT + timedelta(seconds=1)).isoformat()})
        self.store.hashes['rec:feat:user:web-7:purchased'] = self.purchase_hash({'13': AT.isoformat()})
        body = await self.result(user_id='web-7', excluded_ids=[12])
        self.assertEqual(body['recommendations'], ['14', '15'])
        self.assertEqual([row['rank'] for row in body['items']], [1, 2])

    async def test_purchase_finishing_during_sql_is_excluded_on_second_read(self):
        async def finish_purchase(*_):
            self.store.hashes[self.browser_key] = self.purchase_hash({'13': AT.isoformat()})
            return {pid: catalog_card(pid) for pid in (10, 11, 13)}
        self.catalog.side_effect = finish_purchase
        body = await self.result()
        self.assertEqual(body['recommendations'], ['11'])

    async def test_all_neighbors_excluded_returns_empty_without_popularity(self):
        body = await self.result(excluded_ids=[11, 13])
        self.assertEqual(body['recommendations'], [])
        self.assertFalse(body['is_fallback'])
        self.assertEqual(body['status'], 'ok')

    async def test_absent_catalog_candidates_are_not_replaced_with_popularity(self):
        self.catalog.return_value = {10: catalog_card(10), 11: catalog_card(11)}
        body = await self.result()
        self.assertEqual(body['recommendations'], ['11'])
        self.assertFalse(body['is_fallback'])

    async def test_price_filter_precedes_limit_and_preserves_neighbor_order(self):
        products = [15, 12, 17, 11, 19, 18, 16, 14, 13, 21, 23, 22, 20]
        self.neighbors.return_value = {10: [(pid, 1 / rank) for rank, pid in enumerate(products, 1)]}
        self.catalog.return_value = {pid: catalog_card(pid) for pid in products}
        self.catalog.return_value[10] = catalog_card(10, price=None)
        self.catalog.return_value[15]['price'] = 0
        self.catalog.return_value[17]['price'] = None
        expected = ['12', '11', '19', '18', '16', '14', '13', '21', '23', '22']
        for limit in (10, 2):
            with self.subTest(limit=limit):
                body = await self.result(limit=limit)
                self.assertEqual(body['recommendations'], expected[:limit])
                self.assertEqual([row['item_id'] for row in body['items']], expected[:limit])
                self.assertEqual([row['rank'] for row in body['items']], list(range(1, limit + 1)))
                self.assertFalse(body['is_fallback'])

    async def test_no_priced_neighbors_returns_empty_without_popularity(self):
        del self.catalog.return_value[13]['price']
        for price in (0, None, -1, float('nan'), float('inf'), True, '20'):
            with self.subTest(price=price):
                self.catalog.return_value[11]['price'] = price
                body = await self.result()
                self.assertEqual(body['recommendations'], [])
                self.assertEqual(body['items'], [])
                self.assertFalse(body['is_fallback'])
                self.assertEqual(body['status'], 'ok')

    async def test_only_empty_relation_list_can_use_popularity_with_exclusions(self):
        self.neighbors.return_value = {10: []}
        base = self.app.state.fallback.recommend('base')['recommendations']
        self.store.hashes[self.browser_key] = self.purchase_hash({base[0]: AT.isoformat()})
        body = await self.result(excluded_ids=[int(base[1])])
        self.assertTrue(body['is_fallback'])
        self.assertEqual(body['fallback_reason'], 'detail_no_neighbors')
        self.assertTrue(body['recommendations'])
        self.assertNotIn(base[0], body['recommendations'])
        self.assertNotIn(base[1], body['recommendations'])

    async def test_empty_relation_fallback_never_relaxes_all_product_exclusions(self):
        self.neighbors.return_value = {10: []}
        base = self.app.state.fallback.recommend('base', limit=200)['recommendations']
        body = await self.result(excluded_ids=list(map(int, base)))
        self.assertEqual(body['recommendations'], [])
        self.assertEqual(body['items'], [])

    async def test_missing_anchor_fails_closed(self):
        self.catalog.return_value = {11: catalog_card(11)}
        body = await self.result()
        self.assertEqual(body['status'], 'unavailable')
        self.assertEqual(body['fallback_reason'], FallbackReason.ANCHOR_PRODUCT_UNAVAILABLE)
        self.assertEqual(body['recommendations'], [])

    async def test_nonfinite_relation_similarity_fails_closed(self):
        for value in (float('nan'), float('inf'), float('-inf')):
            with self.subTest(similarity=str(value)):
                self.neighbors.return_value = {10: [(13, value)]}
                body = await self.result()
                self.assertEqual(body['status'], 'unavailable')
                self.assertEqual(body['fallback_reason'], FallbackReason.DETAIL_INPUTS_UNAVAILABLE)
                self.assertEqual(body['recommendations'], [])

    async def test_redis_failure_or_unverified_recovery_fails_closed(self):
        from redis.exceptions import ConnectionError
        for error in (ConnectionError('fixture'), OnlineFeatureReadError('fixture')):
            with self.subTest(error=type(error).__name__):
                self.recovery.side_effect = error
                body = await self.result()
                self.assertEqual(body['status'], 'unavailable')
                self.assertEqual(body['recommendations'], [])

    async def test_redis_restart_between_reads_fails_closed(self):
        self.recovery.side_effect = ['redis-a', 'redis-b']
        body = await self.result()
        self.assertEqual(body['fallback_reason'], FallbackReason.REDIS_NOT_READY)
        self.assertEqual(body['recommendations'], [])

    async def test_malformed_purchase_hash_fails_closed(self):
        for row in ({'items': '{'}, {'items': '[]'}, {'other': 'value'},
                    {'items': '{"13":"not-a-time"}'}):
            with self.subTest(row=row):
                self.store.hashes[self.browser_key] = row
                body = await self.result()
                self.assertEqual(body['status'], 'unavailable')
                self.assertEqual(body['recommendations'], [])

    async def test_purchase_checkpoint_waits_for_browser_partition_then_excludes_purchase(self):
        marker = {'run_id': 'detail-run', 'partition': 2, 'offset': 7}
        for positions in ({}, {'2': 'detail-run:2:6'}, {'2': 'other-run:2:7'}, {'2': 'detail-run:1:7'}):
            with self.subTest(positions=positions):
                self.store.hashes[self.browser_key] = self.purchase_hash({}, last_positions=json.dumps(positions))
                body = await self.result(last_purchase_position=marker)
                self.assertEqual(body['fallback_reason'], FallbackReason.ACTION_NOT_APPLIED)
                self.assertEqual(body['recommendations'], [])
        self.store.hashes[self.browser_key] = self.purchase_hash(
            {'13': AT.isoformat()}, last_positions=json.dumps({'2': 'detail-run:2:7'}))
        body = await self.result(last_purchase_position=marker)
        self.assertEqual(body['recommendations'], ['11'])

    async def test_purchase_checkpoint_rejects_different_replay_and_malformed_positions(self):
        marker = {'run_id': 'detail-run', 'partition': 2, 'offset': 7}
        body = await self.result(last_purchase_position={**marker, 'run_id': 'different'})
        self.assertEqual(body['fallback_reason'], FallbackReason.ACTION_NOT_APPLIED)
        for value in ('{', '[]', 'null', '7', '{"2":"broken"}', '{"2":9}'):
            with self.subTest(value=value):
                self.store.hashes[self.browser_key] = self.purchase_hash({}, last_positions=value)
                body = await self.result(last_purchase_position=marker)
                self.assertEqual(body['status'], 'unavailable')
                self.assertEqual(body['recommendations'], [])

    async def test_live_purchase_checkpoint_accepts_live_writer_with_null_ack_run(self):
        self.store.hashes[self.browser_key] = self.purchase_hash(
            {'13': AT.isoformat()}, last_positions=json.dumps({'1': 'live-writer:1:9'}))
        body = await self.result(replay_status='no_replay', replay_run_id=None,
                                 last_purchase_position={'run_id': None, 'partition': 1, 'offset': 9})
        self.assertEqual(body['recommendations'], ['11'])

    async def test_invalid_detail_context_is_rejected_before_dependencies(self):
        for changes in ({'current_product_id': 0}, {'current_product_id': 2**63},
                        {'current_product_id': '10'}, {'page': 'home'},
                        {'raw_session_id': 'web-invalid'}, {'source': 'replay'},
                        {'last_purchase_position': {'run_id': None, 'partition': -1, 'offset': 1}}):
            with self.subTest(changes=changes):
                status, _, body, _ = await request_detail(self.app, {**self.payload, **changes})
                self.assertEqual(status, 422, body)
        self.neighbors.assert_not_awaited()

    async def test_deadline_cancels_dependency_and_returns_empty_unavailable(self):
        cancelled = asyncio.Event()
        async def blocked(*_):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        self.neighbors.side_effect = blocked
        self.app.state.request_timeout = .03
        body = await self.result()
        self.assertEqual(body['fallback_reason'], FallbackReason.DEADLINE)
        self.assertEqual(body['recommendations'], [])
        await asyncio.wait_for(cancelled.wait(), 1)

    async def test_client_disconnect_cancels_dependency_without_response_cards(self):
        entered, cancelled, disconnected = asyncio.Event(), asyncio.Event(), asyncio.Event()
        async def blocked(*_):
            try:
                entered.set()
                await asyncio.Event().wait()
            finally:
                cancelled.set()
        self.neighbors.side_effect = blocked
        task = asyncio.create_task(request_detail(self.app, self.payload, disconnect_event=disconnected))
        await asyncio.wait_for(entered.wait(), 1)
        disconnected.set()
        status, _, body, _ = await asyncio.wait_for(task, 1)
        self.assertEqual(status, 499)
        self.assertIsNone(body)
        await asyncio.wait_for(cancelled.wait(), 1)


@unittest.skipUnless(os.getenv('DETAIL_TEST_DSN') and os.getenv('DETAIL_TEST_REDIS_URL'),
                     'requires isolated detail PostgreSQL and Redis')
class DetailDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from psycopg_pool import AsyncConnectionPool
        from redis.asyncio import Redis
        self.pool = AsyncConnectionPool(os.environ['DETAIL_TEST_DSN'], min_size=1, max_size=2,
                                        kwargs={'autocommit': True}, open=False)
        await self.pool.open(wait=True)
        self.addAsyncCleanup(self.pool.close)
        self.store = Redis.from_url(os.environ['DETAIL_TEST_REDIS_URL'], decode_responses=True)
        self.addAsyncCleanup(self.store.aclose)
        self.run = 'detail-' + uuid4().hex
        self.bundle = make_bundle(self.run)
        self.raw = 'web-' + str(uuid4())
        self.payload = {'page': 'detail', 'source': 'web', 'raw_session_id': self.raw,
                        'current_product_id': 211001, 'replay_status': 'replaying',
                        'replay_run_id': self.run, 'replay_at': AT.isoformat(), 'pending': True}
        async with self.pool.connection() as conn:
            await conn.execute('''CREATE SCHEMA IF NOT EXISTS rec; CREATE SCHEMA IF NOT EXISTS catalog;
                CREATE TABLE IF NOT EXISTS rec.recommendation_relation_version (
                    retriever_version text PRIMARY KEY, state text NOT NULL);
                CREATE TABLE IF NOT EXISTS rec.item_neighbor (retriever_version text NOT NULL,
                    source_item_id bigint NOT NULL, neighbor_item_id bigint NOT NULL,
                    neighbor_rank integer NOT NULL, similarity double precision NOT NULL);
                CREATE TABLE IF NOT EXISTS catalog.product_history (product_id bigint NOT NULL,
                    category_id bigint, category_code text, brand text, price numeric,
                    observed_at timestamptz NOT NULL, source text NOT NULL, event_seq bigint NOT NULL);''')
            await conn.execute('INSERT INTO rec.recommendation_relation_version VALUES (%s,%s)',
                               (self.bundle.version.retriever_version, 'ready'))
            async with conn.cursor() as cur:
                await cur.executemany('INSERT INTO rec.item_neighbor VALUES (%s,%s,%s,%s,%s)', [
                    (self.bundle.version.retriever_version, 211001, pid, rank, 1/rank)
                    for rank, pid in enumerate([211003, 211002, 211004, 211005], 1)])
                await cur.executemany('INSERT INTO catalog.product_history VALUES (%s,%s,%s,%s,%s,%s,%s,%s)', [
                    (pid, 7, 'electronics.smartphone', 'fixture', price, at, self.run, i)
                    for i, (pid, price, at) in enumerate([
                        (211001, 10, AT), (211002, 20, AT), (211003, 30, AT),
                        (211003, 999, AT + timedelta(seconds=1)),
                        (211004, 40, AT + timedelta(seconds=1))])])
        self.addAsyncCleanup(self.cleanup_rows)
        self.browser_key = f'rec:feat:browser:{self.raw}:purchased'
        await self.store.hset('rec:redis:recovered', mapping={
            'redis_run_id': (await self.store.info('server'))['run_id'], 'replay_run_id': self.run,
            'checked_at': datetime.now(timezone.utc).isoformat()})
        self.enterContext(patch.object(main, 'internal_token', b'fixture-token'))
        self.enterContext(patch.dict(os.environ, {'REC_RELATION_CACHE_TTL_S': '0'}))
        @asynccontextmanager
        async def resources(app):
            app.state.online_stores = {0: self.store}
            app.state.request_bundles = SimpleNamespace(pin=lambda: self.bundle)
            app.state.relation_pool = self.pool
            yield
        self.app = main.create_app(resources)
        await self.enterAsyncContext(self.app.router.lifespan_context(self.app))

    async def cleanup_rows(self):
        async with self.pool.connection() as conn:
            await conn.execute('DELETE FROM rec.item_neighbor WHERE retriever_version=%s', (self.bundle.version.retriever_version,))
            await conn.execute('DELETE FROM rec.recommendation_relation_version WHERE retriever_version=%s', (self.bundle.version.retriever_version,))
            await conn.execute('DELETE FROM catalog.product_history WHERE source=%s', (self.run,))
        await self.store.delete(self.browser_key)

    async def test_real_sql_preserves_neighbor_rank_and_catalog_cutoff(self):
        status, _, body, _ = await request_detail(self.app, self.payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(body['recommendations'], ['211003', '211002'])
        self.assertEqual([item['price'] for item in body['items']], [30.0, 20.0])
        self.assertFalse(body['is_fallback'])

    async def test_real_redis_purchase_hash_and_stale_recovery_marker_fail_closed(self):
        await self.store.hset(self.browser_key, mapping={
            'items': json.dumps({'211003': AT.isoformat()}),
            'last_positions': json.dumps({'2': self.run + ':2:7'})})
        payload = {**self.payload, 'last_purchase_position': {'run_id': self.run, 'partition': 2, 'offset': 7}}
        status, _, body, _ = await request_detail(self.app, payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(body['recommendations'], ['211002'])
        await self.store.hset('rec:redis:recovered', 'redis_run_id', 'previous-process')
        status, _, body, _ = await request_detail(self.app, payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(body['status'], 'unavailable')
        self.assertEqual(body['recommendations'], [])

    async def test_real_sql_only_latest_price_at_replay_time_counts(self):
        async with self.pool.connection() as conn, conn.cursor() as cur:
            await cur.executemany('INSERT INTO catalog.product_history VALUES (%s,%s,%s,%s,%s,%s,%s,%s)', [
                (pid, 7, 'electronics.smartphone', 'fixture', price, at, self.run, sequence)
                for sequence, (pid, price, at) in enumerate([
                    (211003, 0, AT), (211005, 50, AT - timedelta(seconds=1)), (211005, None, AT)
                ], 10)])
        for seconds, expected, prices in (
                (0, ['211002'], [20.0]),
                (1, ['211003', '211002', '211004'], [999.0, 20.0, 40.0])):
            with self.subTest(seconds=seconds):
                payload = {**self.payload, 'replay_at': (AT + timedelta(seconds=seconds)).isoformat()}
                status, _, body, _ = await request_detail(self.app, payload)
                self.assertEqual(status, 200, body)
                self.assertEqual(body['recommendations'], expected)
                self.assertEqual([row['price'] for row in body['items']], prices)
                self.assertFalse(body['is_fallback'])

    async def test_real_sql_nonfinite_prices_are_excluded(self):
        for value in ('NaN', 'Infinity', '-Infinity'):
            with self.subTest(price=value):
                async with self.pool.connection() as conn:
                    await conn.execute('''UPDATE catalog.product_history SET price=%s::numeric
                        WHERE product_id=211003 AND source=%s AND observed_at<=%s''',
                        (value, self.run, AT))
                status, _, body, _ = await request_detail(self.app, self.payload)
                self.assertEqual(status, 200, body)
                self.assertEqual(body['recommendations'], ['211002'])
                self.assertEqual([row['price'] for row in body['items']], [20.0])
                self.assertFalse(body['is_fallback'])
