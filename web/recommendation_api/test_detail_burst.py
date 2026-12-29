"""Detailed admission and time-bounded catalog reuse."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import detail_recommendations as detail
from serving_tasks import PersonalizationSkipped, RankExecutor


class Catalog:
    calls = 0

    @asynccontextmanager
    async def connection(self):
        yield self

    cursor = transaction = connection

    async def _columns(self, cursor):
        return 'observed', 'source', 'sequence'

    async def execute(self, sql, params=None):
        if params:
            self.at = params[-1]

    async def fetchone(self):
        return (10 if self.at < 10 else None,)

    async def fetchall(self):
        self.calls += 1
        rows = [(1, 'test', 2, 'brand', self.at)]
        if self.at >= 10:
            rows.append((2, 'test', 2, 'brand', 20))
        return rows


class DetailBurst(unittest.IsolatedAsyncioTestCase):
    async def test_wait_and_bounded_overflow(self):
        rank = RankExecutor(1, max_personalized_inflight=1)
        self.addAsyncCleanup(rank.close)

        async def take():
            async with rank.detail_slot():
                return rank._admitted

        with rank.admission():
            pending = asyncio.create_task(take())
            await asyncio.sleep(0)
            self.assertEqual(rank._waiting, 1)
            with self.assertRaises(PersonalizationSkipped):
                await take()
        self.assertEqual(await pending, 1)
        self.assertEqual((rank._waiting, rank._admitted), (0, 0))

    async def test_timeout_and_cancellation_release_waiter(self):
        rank = RankExecutor(1, max_personalized_inflight=1)
        self.addAsyncCleanup(rank.close)
        async def blocked():
            async with rank.detail_slot():
                self.fail()

        with rank.admission():
            with self.assertRaises(PersonalizationSkipped):
                await blocked()
            with self.assertRaises(TimeoutError):
                async with asyncio.timeout(0):
                    await blocked()
            self.assertEqual(rank._waiting, 0)

    async def test_boundary_rewind_copy_and_expiry(self):
        db = Catalog()
        state = SimpleNamespace(relation_pool=db, read_candidate_inputs=db)
        request = SimpleNamespace(app=SimpleNamespace(state=state))

        async def read(at):
            return await detail._catalog(request, {1, 2}, at)

        with patch.object(detail, 'monotonic', return_value=0) as clock:
            (await read(7))[1]['price'] = -1
            self.assertEqual((await read(9))[1]['price'], 7)
            self.assertEqual(db.calls, 1)
            self.assertIn(2, await read(10))
            self.assertNotIn(2, await read(6))
            clock.return_value = 5
            await read(6)
            self.assertEqual(db.calls, 4)
