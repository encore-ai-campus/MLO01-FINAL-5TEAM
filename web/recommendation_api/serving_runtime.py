"""Initialize the optional relation lookup stage of the recommendation API."""

import asyncio
import json
import logging
import os
from contextlib import ExitStack, asynccontextmanager
from threading import Lock

import boto3
from botocore.config import Config
from psycopg import Error as DatabaseError
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from bundle_storage import BundleStorage
from feature_store import feature_clients
from online_candidates import CandidateInputs
from online_ranking import prepare_ranking_assets, rank_recommendations
from online_session import interest_item_ids, read_session_inputs
from relation_lookup import require_ready, require_ready_async, warm_detail_relations
from request_bundle import BundleUnavailable, RequestBundles
from ranking_input_version import runtime_input_code_version


def _read_components(store, version, raw_manifest):
    manifest = json.loads(raw_manifest)
    if not isinstance(manifest, dict):
        raise BundleUnavailable("Invalid recommendation manifest")
    settings = manifest.get("settings", manifest)
    if not isinstance(settings, dict):
        raise BundleUnavailable("Invalid manifest settings")
    for key in ("retriever_version", "ranker_version", "feature_schema_version", "policy_version"):
        expected = getattr(version, key)
        if type(settings.get(key)) is not type(expected) or settings[key] != expected:
            raise BundleUnavailable("Current pointer and manifest disagree on " + key)
    checksums = manifest.get("checksums")
    required = ("ranker.txt", "feature_schema.json", "policy.json")
    if not isinstance(checksums, dict) or any(key not in checksums for key in required):
        raise BundleUnavailable("Missing checksums for model, feature schema or policy")
    selection_files = ("serving-selection.json", "ranking-comparison.json")
    if any(key in checksums for key in selection_files):
        if not all(key in checksums for key in selection_files):
            raise BundleUnavailable("Ranking selection and comparison must be published together")
        required += selection_files
    if version.feature_schema_version != runtime_input_code_version():
        raise BundleUnavailable("Recommendation input version differs from the packaged calculation code")
    # Validate registration even when online stores are not configured yet.
    components = store.read_components(version.bundle_key, {key: checksums[key] for key in required})
    schema = json.loads(components["feature_schema.json"])
    if not isinstance(schema, dict) or schema.get("input_code_version") != version.feature_schema_version:
        raise BundleUnavailable("Recommendation schema and registered input version disagree")
    # The CSV is an import artifact. The API reads the ready version in PostgreSQL.
    return components


def load_bundle_assets(store, pool, version, raw_manifest):
    """Verify assets and relation state for callers that own a synchronous pool."""
    components = _read_components(store, version, raw_manifest)
    try:
        with pool.connection() as conn:
            require_ready(conn, version.retriever_version)
    except (PoolTimeout, DatabaseError) as exc:
        raise BundleUnavailable("Cannot verify relation readiness") from exc
    return components


def relation_pool_settings():
    """Return per-worker limits. Multiple workers can share a fixed connection budget."""
    maximum = int(os.getenv("REC_DB_POOL_MAX", "8"))
    minimum = int(os.getenv("REC_DB_POOL_MIN", str(min(4, maximum))))
    if not 1 <= minimum <= maximum:
        raise ValueError("Expected 1 <= REC_DB_POOL_MIN <= REC_DB_POOL_MAX")
    return {"min_size": minimum, "max_size": maximum}


async def _verify_and_warm(pool, version):
    async with asyncio.timeout(2), pool.connection() as conn:
        await require_ready_async(conn, version.retriever_version)
    try:
        async with asyncio.timeout(1):
            await warm_detail_relations(pool, version)
    except (TimeoutError, PoolTimeout, DatabaseError, BundleUnavailable, ValueError) as exc:
        logging.getLogger("uvicorn.error").warning("relation_warm_failed error=%s", type(exc).__name__)


def relation_pool(dsn):
    return AsyncConnectionPool(
        dsn, **relation_pool_settings(), timeout=2,
        check=AsyncConnectionPool.check_connection, max_idle=120, reconnect_timeout=10,
        kwargs={"autocommit": True, "connect_timeout": 2,
                "keepalives": 1, "keepalives_idle": 15,
                "keepalives_interval": 5, "keepalives_count": 3},
        open=False,
    )


async def _probe_available_connections(pool):
    # pool.check() temporarily drains the queue and grows an idle pool.
    # Rotate the available FIFO connections through the checkout check.
    for _ in range(pool.get_stats().get("pool_available", 0)):
        stats = pool.get_stats()
        if stats.get("requests_waiting") or stats["pool_available"] < 1:
            break
        async with pool.connection(timeout=0.5):
            pass


async def _check_idle_relations(pool):
    # Probe idle connections before the proxy's 60s inactivity boundary.
    # Keep the existing checkout validation for failures between checks.
    while True:
        await asyncio.sleep(30)
        try:
            await _probe_available_connections(pool)
        except Exception as exc:
            logging.getLogger("uvicorn.error").warning(
                "relation_pool_check_failed error=%s", type(exc).__name__,
            )


@asynccontextmanager
async def _relation_maintenance(pool):
    task = asyncio.create_task(_check_idle_relations(pool), name="relation-pool-check")
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def serving_lifespan(app):
    bucket = os.getenv("REC_BUNDLE_BUCKET")
    key = os.getenv("REC_CURRENT_KEY")
    dsn = os.getenv("REC_RELATION_DSN")
    if not any((bucket, key, dsn)):
        yield
        return
    if not all((bucket, key, dsn)):
        raise RuntimeError("Set REC_BUNDLE_BUCKET, REC_CURRENT_KEY and REC_RELATION_DSN together")
    refresh_seconds = float(os.getenv("REC_BUNDLE_REFRESH_SECONDS", "5"))
    pool = relation_pool(dsn)
    async with pool, feature_clients() as online_stores, _relation_maintenance(pool):
        with ExitStack() as storage:
            store_lock = Lock()
            bundle_store = None

            def store():
                # Both background readers may retry credential discovery after
                # a cold failure. Initialize one client before issuing their reads.
                nonlocal bundle_store
                with store_lock:
                    if bundle_store is None:
                        s3 = boto3.client(
                            "s3", endpoint_url=os.getenv("REC_S3_ENDPOINT_URL") or None,
                            config=Config(connect_timeout=1, read_timeout=2, retries={"total_max_attempts": 1}),
                        )
                        storage.callback(s3.close)
                        bundle_store = BundleStorage(s3, bucket)
                    return bundle_store

            async def verify_ready(version):
                await _verify_and_warm(pool, version)

            def read_object(name):
                return store().read_object(name)

            def load_assets(version, raw):
                components = _read_components(store(), version, raw)
                if online_stores:
                    return prepare_ranking_assets(components, version=version)
                return components

            bundles = RequestBundles(key, read_object, load_assets, verify_ready=verify_ready)
            async with bundles.serving(refresh_seconds):
                app.state.relation_pool = pool
                app.state.request_bundles = bundles
                app.state.read_fallback_object = read_object
                if online_stores:
                    state = app.state
                    state.online_stores = online_stores
                    state.feature_definition_version = os.environ.get("REC_FEATURE_DEFINITION_VERSION") or "1"
                    state.read_session_inputs = read_session_inputs
                    state.interest_item_ids = interest_item_ids
                    state.read_candidate_inputs = CandidateInputs()
                    state.rank_recommendations = rank_recommendations
                try:
                    yield
                finally:
                    if online_stores:
                        del state.rank_recommendations, state.read_candidate_inputs
                        del state.interest_item_ids, state.read_session_inputs
                        del state.feature_definition_version, state.online_stores
                    del app.state.read_fallback_object
                    del app.state.request_bundles
                    del app.state.relation_pool
