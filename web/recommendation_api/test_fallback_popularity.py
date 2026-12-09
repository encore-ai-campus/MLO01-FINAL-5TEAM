"""Regression coverage for the memory-only recommendation fallback (stdlib only)."""
import json
import unittest
from hashlib import sha256

from fallback_popularity import FallbackPopularity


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
