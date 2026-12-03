"""Cancellation regressions for shared queries; no external database is used."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from online_candidates import CandidateInputs
import relation_lookup


class SharedLookupCancellationTests(unittest.IsolatedAsyncioTestCase):
    def lookup(self, kind, factory):
        """Keep the production coalescing path and replace only dependency I/O."""
        if kind == "relation":
            @asynccontextmanager
            async def connection():
                yield object()

            pool = SimpleNamespace(connection=connection)
            bundle = SimpleNamespace(version=SimpleNamespace(
                retriever_version="cancel-fixture", rec_model_version="model-fixture",
            ))
            self.enterContext(patch.dict("os.environ", {"REC_RELATION_CACHE_TTL_S": "0"}))
            async def get_many(products):
                return await factory()

            self.enterContext(patch.object(
                relation_lookup.PostgresRelationReader, "get_many_async", side_effect=get_many,
            ))

            async def read():
                return await relation_lookup.read_neighbors_async(pool, bundle, [1], "fixture")
            return read
        candidate = CandidateInputs()
        inflight = candidate._inflight_catalog if kind == "catalog" else candidate._inflight_cand_feat

        async def read():
            return await candidate._coalesced(inflight, "fixture", factory)
        return read

    async def test_cancel_first_waiter_preserves_remaining_result(self):
        for kind in ("relation", "catalog", "candidate_features"):
            with self.subTest(kind=kind):
                started, release = asyncio.Event(), asyncio.Event()
                calls = 0

                async def fetch():
                    nonlocal calls
                    calls += 1
                    started.set()
                    await release.wait()
                    return {1: [(2, 0.5)]}

                read = self.lookup(kind, fetch)
                first = asyncio.create_task(read())
                await asyncio.wait_for(started.wait(), 1)
                survivor = asyncio.create_task(read())
                await asyncio.sleep(0)
                first.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await first
                self.assertFalse(survivor.done())
                release.set()
                result = await asyncio.wait_for(survivor, 1)
                self.assertEqual(list(result[1]), [(2, 0.5)])
                self.assertEqual(calls, 1)

    async def test_last_waiter_cancellation_releases_work_and_allows_retry(self):
        for kind in ("relation", "catalog", "candidate_features"):
            with self.subTest(kind=kind):
                started, stopped = asyncio.Event(), asyncio.Event()
                calls = 0

                async def fetch():
                    nonlocal calls
                    calls += 1
                    if calls == 1:
                        try:
                            started.set()
                            await asyncio.Event().wait()
                        finally:
                            stopped.set()
                    return {1: [(3, 0.7)]}

                read = self.lookup(kind, fetch)
                abandoned = asyncio.create_task(read())
                await asyncio.wait_for(started.wait(), 1)
                abandoned.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await abandoned
                await asyncio.wait_for(stopped.wait(), 1)
                retry = await asyncio.wait_for(read(), 1)
                self.assertEqual(list(retry[1]), [(3, 0.7)])
                self.assertEqual(calls, 2)

    async def test_failed_shared_query_reaches_waiters_and_does_not_poison_retry(self):
        for kind in ("relation", "catalog", "candidate_features"):
            with self.subTest(kind=kind):
                started, release = asyncio.Event(), asyncio.Event()
                calls, loop_errors = 0, []
                loop = asyncio.get_running_loop()
                previous_handler = loop.get_exception_handler()
                loop.set_exception_handler(lambda _, context: loop_errors.append(context))
                try:
                    async def fetch():
                        nonlocal calls
                        calls += 1
                        if calls == 1:
                            started.set()
                            await release.wait()
                            raise RuntimeError("controlled dependency failure")
                        return {1: [(4, 0.9)]}

                    read = self.lookup(kind, fetch)
                    first = asyncio.create_task(read())
                    await asyncio.wait_for(started.wait(), 1)
                    second = asyncio.create_task(read())
                    await asyncio.sleep(0)
                    release.set()
                    errors = await asyncio.gather(first, second, return_exceptions=True)
                    self.assertTrue(all(isinstance(error, RuntimeError) for error in errors))
                    self.assertTrue(all(str(error) == "controlled dependency failure" for error in errors))
                    retry = await asyncio.wait_for(read(), 1)
                    self.assertEqual(list(retry[1]), [(4, 0.9)])
                    self.assertEqual(calls, 2)
                    await asyncio.sleep(0)
                    self.assertEqual(loop_errors, [])
                finally:
                    loop.set_exception_handler(previous_handler)
