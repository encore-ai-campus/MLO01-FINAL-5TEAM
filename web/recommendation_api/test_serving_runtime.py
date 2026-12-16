import io
import json
import os
import unittest
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi import FastAPI
from psycopg import AsyncConnection, OperationalError
from psycopg_pool import AsyncConnectionPool

from request_bundle import BundleUnavailable
from ranking_input_version import runtime_input_code_version
from serving_runtime import load_bundle_assets, serving_lifespan


class ServingRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.env = {
            "REC_BUNDLE_BUCKET": "local-test", "REC_CURRENT_KEY": "rec/current.json",
            "REC_RELATION_DSN": "postgresql://localhost/fixture", "REC_DB_POOL_MIN": "2",
            "REC_DB_POOL_MAX": "5", "REC_BUNDLE_REFRESH_SECONDS": "60",
        }
        self.app = FastAPI(lifespan=serving_lifespan)
        self.pool = MagicMock()
        connection = MagicMock()
        self.pool.connection.return_value.__aenter__.return_value = connection
        cursor = connection.cursor.return_value.__aenter__.return_value
        cursor.execute = AsyncMock()
        self.ready = cursor.fetchone = AsyncMock(return_value=("ready",))
        self.pool_factory = self.enterContext(patch("serving_runtime.AsyncConnectionPool", return_value=self.pool))
        self.s3 = self.enterContext(patch("serving_runtime.boto3.client")).return_value
        self.enterContext(patch.dict(os.environ, self.env, clear=True))

        settings = {"retriever_version": "cf-A", "ranker_version": "r1",
                    "feature_schema_version": runtime_input_code_version(), "policy_version": "p1"}
        files = {name: name.encode() for name in ("ranker.txt", "feature_schema.json", "policy.json")}
        files["feature_schema.json"] = json.dumps({"input_code_version": settings["feature_schema_version"]}).encode()
        manifest = json.dumps({"settings": settings,
                               "checksums": {name: sha256(raw).hexdigest() for name, raw in files.items()}}).encode()
        self.objects = {f"rec/A/{name}": raw for name, raw in files.items()}
        self.objects["rec/A/manifest.json"] = manifest
        self.objects["rec/current.json"] = json.dumps({
            "bundle_key": "rec/A/manifest.json", "bundle_sha256": sha256(manifest).hexdigest(),
            "mlflow_model": "rec_recommendation", "rec_model_version": "rec-A", "settings": settings,
        }).encode()
        self.s3.get_object.side_effect = self.read_object

    def read_object(self, *, Bucket, Key):
        self.assertEqual(Bucket, "local-test")
        return {"Body": io.BytesIO(self.objects[Key])}

    async def test_normal_startup_warms_verified_bundle_and_releases_resources(self):
        async with self.app.router.lifespan_context(self.app):
            self.assertIs(self.app.state.relation_pool, self.pool)
            registry = self.app.state.request_bundles
            bundle = registry.pin()
            self.assertEqual(bundle.version.rec_model_version, "rec-A")
            self.assertEqual(bundle.assets["ranker.txt"], b"ranker.txt")
            self.assertEqual(self.app.state.read_fallback_object("rec/current.json"), self.objects["rec/current.json"])
            self.ready.assert_awaited_once()
            options = self.pool_factory.call_args.kwargs
            self.assertEqual((options["min_size"], options["max_size"]), (2, 5))
            self.assertTrue(options["kwargs"]["autocommit"])
            self.pool.__aenter__.assert_awaited_once()
            self.s3.close.assert_not_called()
        self.pool.__aexit__.assert_awaited_once()
        self.s3.close.assert_called_once()
        for name in ("request_bundles", "relation_pool", "read_fallback_object"):
            self.assertFalse(hasattr(self.app.state, name))
        with self.assertRaises(BundleUnavailable):
            registry.pin()

    async def test_actual_async_pool_closes_after_offline_startup(self):
        self.s3.get_object.side_effect = OSError("unavailable")
        with patch("serving_runtime.AsyncConnectionPool", AsyncConnectionPool), \
             patch.object(AsyncConnection, "connect", side_effect=OperationalError("fixture offline")):
            async with self.app.router.lifespan_context(self.app):
                pool = self.app.state.relation_pool
                self.assertIsInstance(pool, AsyncConnectionPool)
                self.assertFalse(pool.closed)
                with self.assertRaises(BundleUnavailable):
                    self.app.state.request_bundles.pin()
            self.assertTrue(pool.closed)

    async def test_cold_storage_failure_keeps_lifespan_alive_and_recovers_on_poll(self):
        self.s3.get_object.side_effect = OSError("unavailable")
        with self.assertLogs("uvicorn.error", level="WARNING"):
            async with self.app.router.lifespan_context(self.app):
                registry = self.app.state.request_bundles
                with self.assertRaises(BundleUnavailable):
                    registry.pin()
                self.s3.get_object.side_effect = self.read_object
                self.ready.return_value = ("loading",)
                self.assertFalse(await registry.refresh())
                with self.assertRaises(BundleUnavailable):
                    registry.pin()
                self.ready.return_value = ("ready",)
                self.assertTrue(await registry.refresh())
                self.assertEqual(registry.pin().version.retriever_version, "cf-A")
        self.pool.__aexit__.assert_awaited_once()
        self.s3.close.assert_called_once()

    async def test_invalid_refresh_interval_unwinds_pool_on_startup_error(self):
        os.environ["REC_BUNDLE_REFRESH_SECONDS"] = "0"
        with self.assertRaisesRegex(ValueError, "interval"):
            async with self.app.router.lifespan_context(self.app):
                self.fail("Invalid refresh interval unexpectedly started")
        self.pool.__aexit__.assert_awaited_once()
        self.s3.get_object.assert_not_called()
        self.assertFalse(hasattr(self.app.state, "request_bundles"))

    async def test_partial_configuration_fails_before_opening_resources(self):
        del os.environ["REC_BUNDLE_BUCKET"]
        with self.assertRaisesRegex(RuntimeError, "together"):
            async with self.app.router.lifespan_context(self.app):
                self.fail("Partial configuration unexpectedly started")
        self.pool_factory.assert_not_called()

    def test_manifest_checks_versions_required_files_and_ready_state(self):
        settings = dict(retriever_version="cf-A", ranker_version="r1",
                        feature_schema_version=runtime_input_code_version(), policy_version="p1")
        version = SimpleNamespace(bundle_key="rec/A/manifest.json", **settings)
        store, pool = MagicMock(), MagicMock()
        store.read_components.return_value = {"feature_schema.json": json.dumps({"input_code_version": settings["feature_schema_version"]}).encode()}
        cursor = pool.connection.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
        cursor.fetchone.return_value = ("ready",)
        files = {name: "a" * 64 for name in ("ranker.txt", "feature_schema.json", "policy.json")}
        def load(settings, files):
            raw = json.dumps({"settings": settings, "checksums": files}).encode()
            return load_bundle_assets(store, pool, version, raw)

        self.assertIs(load(settings, files), store.read_components.return_value)
        store.read_components.assert_called_once_with(version.bundle_key, files)
        cursor.fetchone.return_value = ("loading",)
        with self.assertRaises(BundleUnavailable):
            load(settings, files)
        with self.assertRaisesRegex(BundleUnavailable, "retriever_version"):
            load({**settings, "retriever_version": "cf-B"}, files)
        with self.assertRaisesRegex(BundleUnavailable, "checksums"):
            load(settings, {"ranker.txt": "a" * 64})

    async def test_no_online_store_registration_rejects_foreign_version_and_keeps_previous(self):
        async with self.app.router.lifespan_context(self.app):
            registry = self.app.state.request_bundles
            self.assertFalse(hasattr(self.app.state, "online_stores"))
            previous = registry.pin()
            pointer = json.loads(self.objects["rec/current.json"])
            settings = {**pointer["settings"], "feature_schema_version": "unsupported-input-version"}
            files = {name: self.objects[f"rec/A/{name}"] for name in ("ranker.txt", "policy.json")}
            files["feature_schema.json"] = json.dumps({"input_code_version": settings["feature_schema_version"]}).encode()
            manifest = json.dumps({"settings": settings, "checksums": {name: sha256(raw).hexdigest() for name, raw in files.items()}}).encode()
            self.objects.update({f"rec/B/{name}": raw for name, raw in files.items()})
            self.objects["rec/B/manifest.json"] = manifest
            self.objects["rec/current.json"] = json.dumps({**pointer, "rec_model_version": "rec-B",
                "bundle_key": "rec/B/manifest.json", "bundle_sha256": sha256(manifest).hexdigest(), "settings": settings}).encode()
            with self.assertLogs("uvicorn.error", level="WARNING"):
                self.assertFalse(await registry.refresh())
            self.assertIs(registry.pin(), previous)

    async def test_cold_registration_missing_input_sources_never_claims_a_loaded_model(self):
        with patch("serving_runtime.runtime_input_code_version", side_effect=FileNotFoundError("missing packaged source")), \
             self.assertLogs("uvicorn.error", level="WARNING"):
            async with self.app.router.lifespan_context(self.app):
                with self.assertRaises(BundleUnavailable):
                    self.app.state.request_bundles.pin()

    def test_registration_rejects_schema_even_when_the_pointer_version_is_supported(self):
        settings = dict(retriever_version="cf-A", ranker_version="r1", feature_schema_version=runtime_input_code_version(), policy_version="p1")
        version = SimpleNamespace(bundle_key="rec/A/manifest.json", **settings)
        store = MagicMock()
        store.read_components.return_value = {"feature_schema.json": b'{"input_code_version":"foreign"}'}
        manifest = json.dumps({"settings": settings, "checksums": {name: "a" * 64 for name in ("ranker.txt", "policy.json", "feature_schema.json")}}).encode()
        with self.assertRaisesRegex(BundleUnavailable, "schema"):
            load_bundle_assets(store, MagicMock(), version, manifest)
