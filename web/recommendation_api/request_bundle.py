"""Pin a recommendation bundle when a request starts."""

import asyncio
import json
import logging
import math
import re
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256


logger = logging.getLogger("uvicorn.error")


class BundleUnavailable(Exception):
    """The object store, bundle validator or relation readiness check failed."""


def required_text(record, field):
    value = record.get(field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Missing or invalid {field}")
    return value


@dataclass(frozen=True)
class BundleVersion:
    rec_model_version: str
    retriever_version: str
    ranker_version: str
    feature_schema_version: int | str
    policy_version: str
    bundle_key: str
    bundle_sha256: str

    @classmethod
    def from_current(cls, raw):
        current = json.loads(raw)
        if not isinstance(current, dict) or current.get("mlflow_model") != "rec_recommendation":
            raise ValueError("Expected a recommendation current.json")
        settings = current.get("settings")
        if not isinstance(settings, dict):
            raise ValueError("Missing recommendation bundle settings")
        schema = settings.get("feature_schema_version")
        if type(schema) is not int and not (isinstance(schema, str) and schema.strip()):
            raise ValueError("Invalid feature schema version")
        digest = required_text(current, "bundle_sha256")
        if not re.fullmatch("[0-9a-fA-F]{64}", digest):
            raise ValueError("Invalid manifest SHA-256")
        return cls(
            required_text(current, "rec_model_version"),
            required_text(settings, "retriever_version"),
            required_text(settings, "ranker_version"),
            schema,
            required_text(settings, "policy_version"),
            required_text(current, "bundle_key"),
            digest.lower(),
        )


@dataclass(frozen=True)
class RequestBundle:
    version: BundleVersion
    assets: object


class RequestBundles:
    """Publish verified snapshots on one event loop. Requests keep their reference."""

    def __init__(
        self,
        current_key,
        read_object,
        load_assets,
        *,
        verify_ready=None,
        parse_version=BundleVersion.from_current,
        version_label=lambda version: version.rec_model_version,
    ):
        self.current_key = current_key
        self.read_object = read_object
        self.load_assets = load_assets
        self.verify_ready = verify_ready
        self.parse_version = parse_version
        self.version_label = version_label
        self._current = None
        self._executor = None
        self._refresh_lock = None

    def pin(self):
        bundle = self._current
        if bundle is None:
            raise BundleUnavailable("No verified recommendation bundle")
        return bundle

    def _read_candidate(self, previous):
        version = self.parse_version(self.read_object(self.current_key))
        if previous is not None and previous.version == version:
            return previous
        manifest = self.read_object(version.bundle_key)
        if sha256(manifest).hexdigest() != version.bundle_sha256:
            raise ValueError("Manifest SHA-256 mismatch")
        return RequestBundle(version, self.load_assets(version, manifest))

    async def refresh(self):
        """Poll once during the lifespan. A failed poll preserves the last good bundle."""
        executor = self._executor
        if executor is None:
            raise RuntimeError("Bundle refresh requires an active serving lifespan")
        async with self._refresh_lock:
            if executor is not self._executor:
                raise RuntimeError("Bundle refresher has stopped")
            previous = self._current
            try:
                loop = asyncio.get_running_loop()
                candidate = await loop.run_in_executor(executor, self._read_candidate, previous)
                if candidate is not previous:
                    if self.verify_ready is not None:
                        await self.verify_ready(candidate.version)
                    self._current = candidate
            except Exception as error:
                # Keep serving fallback or the last verified model and retry the source.
                retained_version = self.version_label(previous.version) if previous else None
                logger.warning("bundle_refresh_failed error=%s retained_version=%s",
                               type(error).__name__, retained_version)
                return False
            return True

    @asynccontextmanager
    async def serving(self, refresh_seconds=5.0):
        """Warm once, retry on a timer, and finish all worker I/O before closing storage."""
        if not math.isfinite(refresh_seconds) or refresh_seconds <= 0:
            raise ValueError("Bundle refresh interval must be finite and positive")
        if self._executor is not None:
            raise RuntimeError("Bundle refresher is already running")
        stop = asyncio.Event()
        self._refresh_lock = asyncio.Lock()
        executor = self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="rec-bundle")

        async def watch():
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=refresh_seconds)
                except asyncio.TimeoutError:
                    await self.refresh()

        watcher = None
        try:
            await self.refresh()
            watcher = asyncio.create_task(watch())
            yield self
        finally:
            stop.set()
            try:
                if watcher is not None:
                    await watcher
            finally:
                async with self._refresh_lock:
                    self._executor = None
                    self._current = None
                await asyncio.to_thread(executor.shutdown, wait=True, cancel_futures=True)
