import asyncio
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from serving_runtime import _check_idle_relations, _relation_maintenance


class PoolMaintenanceTests(unittest.IsolatedAsyncioTestCase):
    async def test_skip_busy_and_retry_failed_check(self):
        pool = MagicMock()
        pool.connection.return_value.__aenter__ = AsyncMock(side_effect=[RuntimeError(), None, None])
        pool.get_stats.side_effect = [
            {"pool_available": 0},
            {"pool_available": 1}, {"pool_available": 1, "requests_waiting": 1},
            {"pool_available": 2}, {"pool_available": 2},
            {"pool_available": 2}, {"pool_available": 2}, {"pool_available": 2},
        ]
        sleeps = [None] * 4 + [asyncio.CancelledError()]
        with patch("serving_runtime.asyncio.sleep", side_effect=sleeps) as sleep:
            with self.assertLogs("uvicorn.error", level="WARNING"):
                with self.assertRaises(asyncio.CancelledError):
                    await _check_idle_relations(pool)
        sleep.assert_called_with(30)
        self.assertEqual(pool.connection.call_count, 3)
        self.assertEqual(pool.connection.return_value.__aexit__.await_count, 2)

    async def test_stop_before_pool_closes(self):
        started = asyncio.Event()

        async def wait(pool):
            started.set()
            await asyncio.Event().wait()

        with patch("serving_runtime._check_idle_relations", wait):
            async with _relation_maintenance(MagicMock()):
                await asyncio.wait_for(started.wait(), timeout=1)
                task = next(t for t in asyncio.all_tasks() if t.get_name() == "relation-pool-check")
            self.assertTrue(task.cancelled())
