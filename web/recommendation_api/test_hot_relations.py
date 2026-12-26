"""First detail access should use only the pinned version's preloaded relations."""
import os
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase
from unittest.mock import AsyncMock, MagicMock, patch

import relation_lookup as lookup


class HotRelationTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.pool = MagicMock()
        self.version = SimpleNamespace(retriever_version="a", rec_model_version="r")
        self.bundle = SimpleNamespace(version=self.version)
        self.fetch = self.enterContext(patch.object(
            lookup.PostgresRelationReader, "get_many_async", new_callable=AsyncMock,
            return_value={11: [(22, 0.8)], 12: []},
        ))
        self.enterContext(patch.dict(os.environ, {"REC_HOT_PRODUCT_IDS": "11,12,11",
                                                  "REC_RELATION_CACHE_TTL_S": "5"}))
        await lookup.warm_detail_relations(self.pool, self.version)

    async def test_one_query_then_first_hit_and_no_empty_entry(self):
        self.fetch.assert_awaited_once_with([11, 12])
        found = await lookup.read_neighbors_async(self.pool, self.bundle, [11], "first")
        self.assertEqual(found[11], ((22, 0.8),))
        self.assertEqual(self.fetch.await_count, 1)
        await lookup.read_neighbors_async(self.pool, self.bundle, [12], "empty")
        self.assertEqual(self.fetch.await_count, 2)

    async def test_version_change_bypasses_hot_cache(self):
        self.version.retriever_version = "b"
        await lookup.read_neighbors_async(self.pool, self.bundle, [11], "changed")
        self.assertEqual(self.fetch.await_count, 2)

    async def test_cache_disabled_forces_database(self):
        with patch.dict(os.environ, {"REC_RELATION_CACHE_TTL_S": "0"}):
            await lookup.read_neighbors_async(self.pool, self.bundle, [11], "disabled")
        self.assertEqual(self.fetch.await_count, 2)
