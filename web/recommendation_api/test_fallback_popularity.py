"""Regression coverage for the memory-only recommendation fallback (stdlib only)."""
import asyncio
import json
import unittest
from hashlib import sha256
from unittest.mock import AsyncMock, Mock

from fallback_popularity import FallbackPopularity
from serving_tasks import FallbackRefresh


def row(product, rank, category="phones"):
    return dict(product_id=str(product), category_id="7", category_code=category,
                brand="handset", price=0.0, rank=rank, buyer_count=10 - rank)


class FallbackPopularityTests(unittest.TestCase):
    def setUp(self):
        self.cache = FallbackPopularity.from_image()
        self.base_version = self.cache.recommend("initial")["rec_model_version"]
        self.objects = {}
        self.entries = []

    def publish(self, day, revision, *, run="run-a", adjust=None):
        cutoff = f"2019-11-{day:02}T00:00:00Z"
        version = f"pop-201911{day:02}T000000Z-r{revision}"
        key = f"fallback/{run}/{version}/popular.json"
        document = dict(format_version=2, window_days=7, data_cutoff_utc=cutoff,
                        generated_at_utc=cutoff, replay_run_id=run, list_version=version,
                        publish_request_id="daily", overall=[row(3, 1), row(4, 2)],
                        by_category={"phones": [row(1, 1), row(2, 2), row(3, 3)]})
        if adjust:
            adjust(document)
        body = json.dumps(document).encode()
        checksum = sha256(body).hexdigest()
        self.objects[key] = body
        self.objects[key + ".sha256"] = checksum.encode()
        self.entries.append(dict(data_cutoff_utc=cutoff, list_version=version, sha256=checksum, key=key))
        self.objects[f"fallback/{run}/manifest.json"] = json.dumps(
            dict(replay_run_id=run, versions=self.entries)
        ).encode()
        return version, key

    def refresh(self, as_of, run="run-a", **kwargs):
        return self.cache.refresh(self.objects.__getitem__, run, as_of, **kwargs)

    def test_image_base_returns_ten_cards_with_display_metadata(self):
        result = self.cache.recommend("r")
        self.assertEqual(result["feature_as_of_at"], "2019-11-01T00:00:00Z")
        self.assertTrue(result["is_fallback"])
        self.assertEqual(len(result["recommendations"]), 10)
        self.assertEqual([r["product_id"] for r in result["items"]], result["recommendations"])
        for card in result["items"]:
            self.assertTrue({"category_id", "category_code", "brand", "price"} <= card.keys())

    def test_detail_excludes_current_and_bought_then_fills_from_overall_without_duplicates(self):
        version, _ = self.publish(2, 1)
        self.assertTrue(self.refresh("2019-11-02T12:00:00Z"))
        response = self.cache.recommend("r", category_key="phones", current_product_id=1,
                                        excluded_ids=[2], limit=3, replay_run_id="run-a",
                                        replay_at="2019-11-02T14:00:00Z")
        self.assertEqual(response["rec_model_version"], version)
        self.assertEqual(response["recommendations"], ["3", "4"])
        self.assertEqual([r["rank"] for r in response["items"]], [1, 2])
        self.assertEqual(response["items"][0]["price"], 0.0)

    def test_replay_selects_by_time_and_numeric_revision_and_live_selects_latest(self):
        newest, _ = self.publish(4, 1)
        expected, _ = self.publish(3, 10)
        self.publish(3, 9)
        self.assertTrue(self.refresh("2019-11-03T00:00:00Z"))
        self.assertEqual(self.cache.recommend("r")["rec_model_version"], expected)
        for run, at in [("run-b", "2019-11-03T00:00:00Z"), ("run-a", "2019-11-02T23:59:59Z"),
                        ("run-a", None), ("run-a", "bad timestamp")]:
            with self.subTest(run=run, at=at):
                selected = self.cache.recommend("r", replay_run_id=run, replay_at=at)
                self.assertEqual(selected["rec_model_version"], self.base_version)
        self.assertTrue(self.refresh(None, live=True))
        self.assertEqual(self.cache.recommend("r")["rec_model_version"], newest)

    def test_exhausted_publication_uses_image_base_without_restoring_excluded_products(self):
        original = self.cache.recommend("image")
        hidden_base_product = original["recommendations"][0]
        self.publish(2, 1)
        self.assertTrue(self.refresh("2019-11-02T12:00:00Z"))
        response = self.cache.recommend(
            "r", category_key="phones", current_product_id=1,
            excluded_ids=[2, 3, 4, hidden_base_product], limit=3,
            replay_run_id="run-a", replay_at="2019-11-02T14:00:00Z",
        )
        self.assertEqual(len(response["recommendations"]), 3)
        self.assertFalse({"1", "2", "3", "4", hidden_base_product} & set(response["recommendations"]))
        self.assertEqual(response["rec_model_version"], self.base_version)
        self.assertEqual(response["feature_as_of_at"], original["feature_as_of_at"])
        self.assertEqual([row["rank"] for row in response["items"]], [1, 2, 3])

    def test_all_base_products_excluded_returns_one_verified_card_without_changing_cache(self):
        original = self.cache.recommend("original", limit=200)
        excluded = original["recommendations"]
        for limit in (1, 10):
            with self.subTest(limit=limit):
                response = self.cache.recommend("all-excluded", excluded_ids=excluded, limit=limit)
                self.assertEqual(response["recommendations"], [original["recommendations"][0]])
                self.assertEqual(response["items"], [dict(original["items"][0], rank=1)])
                self.assertTrue(response["is_fallback"])
                self.assertEqual(response["rec_model_version"], original["rec_model_version"])
                self.assertEqual(response["feature_as_of_at"], original["feature_as_of_at"])
        self.assertEqual(self.cache.recommend("original", limit=200), original)

    def test_exhausted_publication_and_base_keep_one_base_card_away_from_current_product(self):
        original = self.cache.recommend("original", limit=200)
        self.publish(2, 1)
        self.assertTrue(self.refresh("2019-11-02T12:00:00Z"))
        response = self.cache.recommend(
            "all-excluded", category_key="phones", current_product_id=original["recommendations"][0],
            excluded_ids=[1, 2, 3, 4, *map(int, original["recommendations"])], limit=10,
            replay_run_id="run-a", replay_at="2019-11-02T14:00:00Z",
        )
        self.assertEqual(response["recommendations"], [original["recommendations"][1]])
        self.assertEqual(response["items"], [dict(original["items"][1], rank=1)])
        self.assertEqual(response["rec_model_version"], self.base_version)
        self.assertEqual(response["feature_as_of_at"], original["feature_as_of_at"])

    def test_single_product_base_still_returns_one_card_when_current_product_is_excluded(self):
        from pathlib import Path
        from fallback_popularity import PopularitySnapshot, BASE_CUTOFF

        document = json.loads(Path(__file__).with_name("fallback_base.json").read_bytes())
        document["overall"] = document["overall"][:1]
        document["by_category"] = {}
        raw = json.dumps(document).encode()
        snapshot = PopularitySnapshot.load(raw, sha256(raw).hexdigest(), "base",
                                           document["list_version"], BASE_CUTOFF)
        cache = FallbackPopularity(snapshot)
        product = document["overall"][0]["product_id"]
        response = cache.recommend("only-product", current_product_id=product,
                                   excluded_ids=[product], limit=1)
        self.assertEqual(response["recommendations"], [product])
        self.assertEqual(response["items"], document["overall"])

    def test_bad_checksum_sidecar_or_body_preserves_last_eligible_version(self):
        first, _ = self.publish(2, 1)
        self.assertTrue(self.refresh("2019-11-02T00:00:00Z"))
        _, key = self.publish(3, 1)
        for name in [key, key + ".sha256"]:
            with self.subTest(name=name):
                original = self.objects[name]
                self.objects[name] = original + b"x"
                with self.assertLogs("uvicorn.error", level="WARNING"):
                    self.assertFalse(self.refresh("2019-11-03T00:00:00Z"))
                self.assertEqual(self.cache.recommend("r")["rec_model_version"], first)
                self.objects[name] = original

    def test_incompatible_metadata_or_identity_never_replaces_valid_list(self):
        first, _ = self.publish(2, 1)
        self.assertTrue(self.refresh("2019-11-02T00:00:00Z"))
        for revision, defect in enumerate(("price", "category_id", "brand", "category_code", "version", "wrong_run"), start=1):
            with self.subTest(defect=defect):
                def change(document):
                    if defect == "version":
                        document["format_version"] = 1
                    elif defect == "wrong_run":
                        document["replay_run_id"] = "run-b"
                    else:
                        del document["by_category"]["phones"][0][defect]
                self.publish(3, revision, adjust=change)
                with self.assertLogs("uvicorn.error", level="WARNING"):
                    self.assertFalse(self.refresh("2019-11-03T00:00:00Z"))
                self.assertEqual(self.cache.recommend("r")["rec_model_version"], first)

    def test_base_cutoff_is_reserved_by_the_publisher(self):
        self.publish(1, 1, run="run-a")
        with self.assertLogs("uvicorn.error", level="WARNING"):
            self.assertFalse(self.refresh("2019-11-01T00:00:00Z"))
        self.assertEqual(self.cache.recommend("r")["rec_model_version"], self.base_version)

    def test_category_code_and_department_match_numeric_category_buckets(self):
        notebook = self.cache.recommend("cat", category_key="computers.notebook", limit=5)
        self.assertTrue(notebook["items"])
        self.assertEqual(notebook["items"][0]["category_code"], "computers.notebook")

        computers = self.cache.recommend("dept", category_key="computers", limit=10)
        self.assertTrue(computers["items"])
        self.assertTrue(all(
            (item.get("category_code") or "").startswith("computers.")
            for item in computers["items"][:5]
        ))

        other = self.cache.recommend("other", category_key="other", limit=5)
        self.assertTrue(other["items"])
        self.assertIsNone(other["items"][0]["category_code"])


class DayCloseTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cache = FallbackPopularity.from_image()
        self.base = self.version()
        self.objects = {}
        self.manifest = {"replay_run_id": "run-a", "versions": [], "days": {}}
        self.store = AsyncMock()
        self.read = Mock(side_effect=self.objects.__getitem__)
        self.refresh = FallbackRefresh(self.cache, self.read, day_close_store=self.store)

    def version(self):
        return self.cache.recommend("r")["rec_model_version"]

    def publish(self, day, revision=1):
        run = self.manifest["replay_run_id"]
        cutoff = f"2019-11-{day:02}T00:00:00Z"
        version = f"pop-201911{day:02}T000000Z-r{revision}"
        key = f"fallback/{run}/{version}/popular.json"
        raw = json.dumps(dict(format_version=2, window_days=7, replay_run_id=run, list_version=version,
                              generated_at=cutoff, data_cutoff_at=cutoff, publish_request_id="daily",
                              overall=[row(day, 1)], by_category={})).encode()
        digest = sha256(raw).hexdigest()
        self.objects[key] = raw
        self.objects[key + ".sha256"] = digest.encode()
        self.manifest["versions"].append(dict(data_cutoff_at=cutoff, list_version=version, sha256=digest, key=key))
        self.manifest["days"][f"2019-11-{day-1:02}"] = {"fallback_sha256": digest}
        self.store.get.return_value = json.dumps(self.manifest)
        return version, key

    async def test_day_close_reads_only_selected_list_and_checksum_from_object_storage(self):
        self.publish(2)
        selected, key = self.publish(3, 10)
        future, _ = self.publish(4)
        self.refresh.observe("run-a", "2019-11-03T00:00:00Z", "replay")
        self.assertTrue(await self.refresh._refresh(*self.refresh.context))
        self.store.get.assert_awaited_once_with("rec:day-close:run-a:manifest")
        self.assertEqual(self.version(), selected)
        self.assertTrue(await self.refresh._refresh(*self.refresh.context))
        self.assertEqual([args.args[0] for args in self.read.call_args_list], [key + ".sha256", key])
        self.refresh.observe(None, None, "live")
        self.assertTrue(await self.refresh._refresh(*self.refresh.context))
        self.assertEqual(self.version(), future)

    async def test_day_close_requires_receipt_and_unique_cutoff_before_reading_objects(self):
        args = ("run-a", "2019-11-03T00:00:00Z", False)
        first, _ = self.publish(2)
        self.assertTrue(await self.refresh._refresh(*args))
        self.read.reset_mock()
        latest, _ = self.publish(3)
        valid = self.store.get.return_value
        missing = json.loads(valid)
        del missing["days"]
        repeated = json.loads(valid)
        repeated["versions"].append(repeated["versions"][-1])
        self.publish(3, 2)  # The highest revision matches the receipt but the cutoff is ambiguous.
        for defect, broken in (("missing days", missing), ("missing receipt", {**missing, "days": {}}),
                               ("duplicate entry", repeated), ("duplicate cutoff", self.manifest)):
            with self.subTest(defect=defect):
                self.store.get.return_value = json.dumps(broken)
                self.assertFalse(await self.refresh._refresh(*args))
                self.assertEqual(self.version(), first)
                self.read.assert_not_called()
        self.store.get.return_value = valid
        self.assertTrue(await self.refresh._refresh(*args))
        self.assertEqual(self.version(), latest)

    async def test_live_publisher_is_checked_before_poll_and_after_late_replay_refresh(self):
        refresh = FallbackRefresh(self.cache, self.read, live_publisher="run-b", day_close_store=self.store)
        replay_at = "2019-11-03T00:00:00Z"
        refresh.observe("run-a", replay_at, "replay")
        first, _ = self.publish(2)
        self.assertTrue(await refresh._refresh(*refresh.context))
        self.assertEqual(self.version(), first)
        late, _ = self.publish(3)
        started, finish = asyncio.Event(), asyncio.Event()

        async def delayed_get(key):
            started.set()
            await finish.wait()
            return self.store.get.return_value

        self.store.get.side_effect = delayed_get
        pending = asyncio.create_task(refresh._refresh(*refresh.context))
        await asyncio.wait_for(started.wait(), 2)
        try:
            refresh.observe(None, None, "live")
            self.assertEqual(self.version(), self.base)
        finally:
            finish.set()
            await pending
        self.assertEqual(self.cache.snapshot_for("run-a", replay_at).version, late)
        self.assertEqual(self.version(), self.base)
        self.store.get.side_effect = None
        self.store.get.return_value = None
        self.assertFalse(await refresh._refresh(*refresh.context))
        self.store.get.assert_awaited_with("rec:day-close:run-b:manifest")
        self.assertEqual(self.version(), self.base)
        self.manifest = {"replay_run_id": "run-b", "versions": [], "days": {}}
        live, _ = self.publish(4)
        self.assertTrue(await refresh._refresh(*refresh.context))
        self.assertEqual(self.version(), live)
        self.store.get.return_value = None
        self.assertFalse(await refresh._refresh(*refresh.context))
        self.assertEqual(self.version(), live)

    async def test_failed_day_close_does_not_adopt_stale_s3_manifest_or_overwrite_good_list(self):
        stale, _ = self.publish(2)
        old = self.store.get.return_value
        self.objects["fallback/run-a/manifest.json"] = old.encode()
        args = ("run-a", "2019-11-05T00:00:00Z", False)
        self.store.get.return_value = None
        self.assertFalse(await self.refresh._refresh(*args))
        self.assertEqual(self.version(), self.base)
        good, _ = self.publish(3)
        self.assertTrue(await self.refresh._refresh(*args))
        self.assertNotEqual(good, stale)
        self.read.reset_mock()
        self.publish(4)
        self.manifest["days"]["2019-11-03"]["fallback_sha256"] = "0" * 64
        for broken in (None, "invalid", old, json.dumps(self.manifest),
                       json.dumps({**self.manifest, "replay_run_id": "other"})):
            self.store.get.return_value = broken
            self.assertFalse(await self.refresh._refresh(*args))
            self.assertEqual(self.version(), good)
        self.read.assert_not_called()

    async def test_no_replay_after_run_change_cannot_reuse_another_runs_publication(self):
        version, _ = self.publish(2)
        self.assertTrue(await self.refresh._refresh("run-a", "2019-11-02T12:00:00Z", False))
        self.assertEqual(self.version(), version)
        self.store.get.return_value = None
        self.refresh.observe("run-b", "2019-11-02T12:00:00Z", "replay")
        self.assertFalse(await self.refresh._refresh(*self.refresh.context))
        self.refresh.observe(None, None, "live")
        self.assertFalse(await self.refresh._refresh(*self.refresh.context))
        self.assertEqual(self.version(), self.base)

    async def wait_for_version(self, version):
        async with asyncio.timeout(1):
            while self.version() != version:
                await asyncio.sleep(0.005)

    async def test_preloads_two_boundaries_without_requests(self):
        first, _ = self.publish(2)
        second, _ = self.publish(3)
        self.refresh.interval = 0.01
        self.store.hmget.return_value = ["replaying", "run-a", "2019-11-02T00:00:00Z"]
        self.refresh.start()
        try:
            for day, version in [(2, first), (3, second)]:
                when = f"2019-11-{day:02}T00:00:00Z"
                self.store.hmget.return_value = ["waiting_daily_batch", "run-a", when]
                await self.wait_for_version(version)
                self.assertEqual(self.read.call_count, 2 * (day - 1))
                self.assertEqual(self.cache.recommend("first", replay_run_id="run-a",
                                                      replay_at=when)["recommendations"], [str(day)])
        finally:
            await self.refresh.close()

    async def test_preload_waits_for_late_publication_without_a_home_visit(self):
        self.store.hmget.return_value = ["replaying", "run-a", "2019-11-02T00:00:01Z"]
        self.store.get.return_value = None
        self.refresh.interval = 0.01
        self.refresh.start()
        try:
            await asyncio.sleep(0.05)
            self.assertEqual(self.version(), self.base)
            self.read.assert_not_called()
            version, _ = self.publish(2)
            await self.wait_for_version(version)
        finally:
            await self.refresh.close()

    async def test_daemon_retries_after_redis_error_and_rejects_invalid_run_before_read(self):
        version, _ = self.publish(2)
        self.store.get.side_effect = [TimeoutError(), self.store.get.return_value]
        self.refresh.interval = 0.02
        self.refresh.observe("bad:key", "2019-11-03T00:00:00Z", "replay")
        self.assertIsNone(self.refresh.context)
        self.refresh.observe("run-a", "2019-11-03T00:00:00Z", "replay")
        with self.assertLogs("uvicorn.error", level="WARNING") as logs:
            self.refresh.start()
            try:
                async with asyncio.timeout(3):
                    while self.version() != version:
                        await asyncio.sleep(0.005)
            finally:
                await self.refresh.close()
        self.assertIn("TimeoutError", logs.output[0])
