import asyncio
import json
import unittest
from hashlib import sha256
from unittest.mock import Mock

from request_bundle import BundleUnavailable, RequestBundles


class RequestBundleTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.objects = {}
        self.ready = {"cf-A", "cf-B"}
        self.read = Mock(wraps=self.read_object)
        self.bundles = RequestBundles("rec/current.json", self.read, self.load_assets, verify_ready=self.verify_ready)
        self.publish("A")

    def publish(self, version):
        key = f"rec/bundles/{version}/manifest.json"
        manifest = json.dumps({"model": version}).encode()
        self.objects[key] = manifest
        self.objects["rec/current.json"] = json.dumps({
            "bundle_key": key, "bundle_sha256": sha256(manifest).hexdigest(),
            "mlflow_model": "rec_recommendation", "mlflow_version": "1",
            "rec_model_version": f"rec-{version}", "transition_id": version,
            "settings": {
                "ranker_version": "ranker-" + version, "retriever_version": "cf-" + version,
                "feature_schema_version": 1, "policy_version": "policy-1",
            },
        }).encode()

    def read_object(self, key):
        try:
            return self.objects[key]
        except KeyError as error:
            raise FileNotFoundError(key) from error

    def load_assets(self, version, manifest):
        return json.loads(manifest)["model"]

    async def verify_ready(self, version):
        if version.retriever_version not in self.ready:
            raise BundleUnavailable("Relation is not ready")

    async def test_overlapping_requests_keep_their_model_and_relation(self):
        verified_b = asyncio.Event()

        async def verify(version):
            await self.verify_ready(version)
            if version.retriever_version == "cf-B":
                verified_b.set()

        self.bundles.verify_ready = verify
        async with self.bundles.serving(refresh_seconds=0.01):
            first = self.bundles.pin()
            self.publish("B")
            # The lifespan watcher, with no incoming request, observes the new pointer.
            await asyncio.wait_for(verified_b.wait(), timeout=5)
            second = self.bundles.pin()
            self.assertEqual((first.assets, first.version.retriever_version), ("A", "cf-A"))
            self.assertEqual((second.assets, second.version.retriever_version), ("B", "cf-B"))

    async def test_unready_relation_then_corrupt_manifest_keep_previous_bundle(self):
        async with self.bundles.serving(refresh_seconds=3600):
            original = self.bundles.pin()
            self.publish("B")
            self.ready.remove("cf-B")
            self.assertFalse(await self.bundles.refresh())
            self.assertIs(self.bundles.pin(), original)
            self.ready.add("cf-B")
            self.objects["rec/bundles/B/manifest.json"] += b" "
            self.assertFalse(await self.bundles.refresh())
            self.assertIs(self.bundles.pin(), original)
            self.publish("B")
            self.assertTrue(await self.bundles.refresh())
            self.assertEqual(self.bundles.pin().assets, "B")

    async def test_missing_pointer_requires_a_previous_verified_bundle(self):
        pointer = self.objects.pop("rec/current.json")
        async with self.bundles.serving(refresh_seconds=3600):
            with self.assertRaises(BundleUnavailable):
                self.bundles.pin()
            self.objects["rec/current.json"] = pointer
            self.assertTrue(await self.bundles.refresh())
            original = self.bundles.pin()
            del self.objects["rec/current.json"]
            self.assertFalse(await self.bundles.refresh())
            self.assertIs(self.bundles.pin(), original)
        with self.assertRaises(BundleUnavailable):
            self.bundles.pin()

    async def test_request_pins_use_only_the_published_snapshot(self):
        async with self.bundles.serving(refresh_seconds=3600):
            original = self.bundles.pin()
            self.read.reset_mock()
            self.publish("B")
            for _ in range(8):
                self.assertIs(self.bundles.pin(), original)
            self.read.assert_not_called()
            self.assertTrue(await self.bundles.refresh())
            self.assertEqual(self.bundles.pin().assets, "B")

    async def test_late_refresh_cannot_reactivate_superseded_version(self):
        checking_b = asyncio.Event()
        release_b = asyncio.Event()
        newer_started = asyncio.Event()
        verified = []

        async def verify(version):
            await self.verify_ready(version)
            if version.retriever_version == "cf-B":
                checking_b.set()
                await asyncio.wait_for(release_b.wait(), timeout=5)
            verified.append(version.retriever_version)

        async def newer_refresh():
            newer_started.set()
            return await self.bundles.refresh()

        self.bundles.verify_ready = verify
        async with self.bundles.serving(refresh_seconds=3600):
            self.publish("B")
            earlier = asyncio.create_task(self.bundles.refresh())
            try:
                await asyncio.wait_for(checking_b.wait(), timeout=5)
                self.ready.add("cf-C")
                self.publish("C")
                later = asyncio.create_task(newer_refresh())
                await asyncio.wait_for(newer_started.wait(), timeout=5)
                self.assertFalse(later.done())
                self.assertEqual(self.bundles.pin().assets, "A")
            finally:
                release_b.set()
                await earlier
            self.assertTrue(earlier.result())
            self.assertTrue(await later)
            self.assertEqual(verified, ["cf-A", "cf-B", "cf-C"])
            self.assertEqual(self.bundles.pin().assets, "C")
