"""Verify a conversion bundle (S3 current.json or legacy local handoff) and open its database pool."""

import asyncio
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import json
import logging
import os
from pathlib import Path, PurePosixPath
import re
from threading import Lock
from time import monotonic

import boto3
from botocore.config import Config
from psycopg import Error as DatabaseError
from psycopg_pool import AsyncConnectionPool

from bundle_storage import BundleStorage
from conversion_predictions import create_kafka_feedback_publisher, feedback_recovery
from request_bundle import BundleUnavailable, RequestBundles, required_text


logger = logging.getLogger('uvicorn.error')
CONVERSION_VERSION_RE = re.compile(r'conversion-\d{4}\.\d{2}\.\d{2}-[1-9]\d*')
SHA256_HEX_RE = re.compile(r'[0-9a-fA-F]{64}')
INPUT_VERSION = 'sequence-input-v1'


def _validate_conversion_version(version):
    if not isinstance(version, str) or not CONVERSION_VERSION_RE.fullmatch(version):
        raise ValueError('Invalid conversion deployment version')
    datetime.strptime(version.split('-')[1], '%Y.%m.%d')
    return version


def _validate_bundle_key(key):
    if not isinstance(key, str) or not key.strip() or '\\' in key or PurePosixPath(key).name != 'purchase.json':
        raise ValueError('Expected the conversion purchase.json bundle')
    return key


def _expected_settings():
    from ml.conversion_model.models.logistic.model import COUPON_MAX, COUPON_MIN
    return {'input_version': INPUT_VERSION, 'coupon': [COUPON_MIN, COUPON_MAX]}


def _build_bundle_model(payload, version, checksum, *, expected_input_version=INPUT_VERSION):
    from ml.conversion_model.models.logistic.bundle_registry import ServingBundle
    from ml.conversion_model.models.logistic.features import HISTORY_SIZE, possible_inputs

    bundle = ServingBundle(payload)
    if bundle.input_version != expected_input_version:
        raise ValueError('Conversion bundle input or coupon settings mismatch')
    bundle.deploy_version = version
    for size in range(1, HISTORY_SIZE + 1):
        possible_inputs(size)
    return ConversionModel(BundleScorer(bundle), version, bundle.input_version, checksum)


@dataclass(frozen=True)
class ConversionBundleVersion:
    conversion_model_version: str
    bundle_key: str
    bundle_sha256: str
    input_version: str
    coupon: tuple[float, float]

    @classmethod
    def from_current(cls, raw):
        pointer = json.loads(raw)
        if not isinstance(pointer, dict) or pointer.get('mlflow_model') != 'rec_conversion':
            raise ValueError('Expected a conversion current.json')
        version = _validate_conversion_version(pointer.get('conversion_model_version'))
        bundle_key = _validate_bundle_key(required_text(pointer, 'bundle_key'))
        digest = required_text(pointer, 'bundle_sha256')
        if not SHA256_HEX_RE.fullmatch(digest):
            raise ValueError('Invalid bundle SHA-256')
        settings = pointer.get('settings')
        expected = _expected_settings()
        if not isinstance(settings, dict) or settings != expected or any(
            type(value) is bool for value in settings['coupon']
        ):
            raise ValueError('Conversion bundle input or coupon settings mismatch')
        coupon = tuple(float(value) for value in settings['coupon'])
        return cls(version, bundle_key, digest.lower(), settings['input_version'], coupon)


def load_conversion_assets(version, payload):
    return _build_bundle_model(
        payload,
        version.conversion_model_version,
        version.bundle_sha256,
        expected_input_version=version.input_version,
    )


@dataclass(frozen=True)
class BundleScorer:
    """Expose the API scorer interface without bypassing ML probability calibration."""

    bundle: object

    @property
    def model_format(self):
        return self.bundle.model.model_format

    @property
    def artifact_sha256(self):
        return self.bundle.model.artifact_sha256

    def predict(self, inputs):
        return self.bundle.predict(inputs)


@dataclass(frozen=True)
class ConversionModel:
    scorer: object
    version: str
    input_version: str
    bundle_sha256: str | None = None

    @classmethod
    def load(cls, directory):
        directory = Path(directory)
        if (directory / 'current.json').exists():
            return cls.load_bundle(directory)
        # Compatibility for the earlier receipt/logistic handoff, without a bundle hash.
        from ml.conversion_model.models.logistic.model import LogisticModel, MODEL_FORMAT
        from ml.conversion_model.models.logistic.features import HISTORY_SIZE, possible_inputs

        receipt = json.loads((directory / 'receipt.json').read_bytes())
        model = LogisticModel.load(directory / 'logistic.json')
        if not isinstance(receipt, dict) or model.artifact_sha256 != receipt.get('model_sha256'):
            raise ValueError('Conversion model checksum mismatch')
        version = receipt.get('deploy_version')
        if not isinstance(version, str) or not version.strip() or '\x00' in version:
            raise ValueError('Missing conversion deployment version')
        if receipt.get('feature_version') != INPUT_VERSION or model.model_format != MODEL_FORMAT:
            raise ValueError('Unsupported conversion model or feature version')
        for size in range(1, HISTORY_SIZE + 1):
            possible_inputs(size)
        return cls(model, version, receipt['feature_version'])

    @classmethod
    def load_bundle(cls, directory):
        pointer = json.loads((directory / 'current.json').read_bytes())
        if not isinstance(pointer, dict):
            raise ValueError('Expected a conversion current version object')
        version = _validate_conversion_version(pointer.get('conversion_model_version'))
        _validate_bundle_key(pointer.get('bundle_key'))
        # Deployment stages these two verified originals together. Never resolve
        # the remote object key as a local filesystem path.
        payload = (directory / 'purchase.json').read_bytes()
        checksum = sha256(payload).hexdigest()
        if checksum != pointer.get('bundle_sha256'):
            raise ValueError('Conversion bundle checksum mismatch')
        if pointer.get('settings') != _expected_settings():
            raise ValueError('Conversion bundle input or coupon settings mismatch')
        return _build_bundle_model(payload, version, checksum)


class ModelLoader:
    def __init__(self, directory):
        self.directory = Path(directory) if directory else None
        self.lock = asyncio.Lock()
        self.current = None
        self.retry_at = 0.0

    async def get(self):
        if self.current is not None or self.directory is None or monotonic() < self.retry_at:
            return self.current
        async with self.lock:
            if self.current is None and monotonic() >= self.retry_at:
                try:
                    self.current = await asyncio.to_thread(ConversionModel.load, self.directory)
                except (OSError, ValueError, TypeError, KeyError, ImportError) as exc:
                    self.retry_at = monotonic() + 2
                    logger.warning('conversion model unavailable reason=%s', type(exc).__name__)
        return self.current


class S3ModelLoader:
    """Expose the current RequestBundles conversion snapshot using ModelLoader's interface."""

    def __init__(self, bundles):
        self._bundles = bundles

    @property
    def current(self):
        try:
            return self._bundles.pin().assets
        except BundleUnavailable:
            return None

    async def get(self):
        return self.current


def _s3_bundle_config():
    current_key = (os.getenv('CONVERSION_CURRENT_KEY') or '').strip()
    explicit_bucket = (os.getenv('CONVERSION_BUNDLE_BUCKET') or '').strip()
    explicit_endpoint = (os.getenv('CONVERSION_S3_ENDPOINT_URL') or '').strip()
    if not current_key:
        if explicit_bucket or explicit_endpoint:
            raise RuntimeError(
                'Set CONVERSION_CURRENT_KEY together with CONVERSION_BUNDLE_BUCKET or CONVERSION_S3_ENDPOINT_URL'
            )
        return None
    bucket = explicit_bucket or (os.getenv('REC_BUNDLE_BUCKET') or '').strip()
    if not bucket:
        raise RuntimeError(
            'CONVERSION_BUNDLE_BUCKET or REC_BUNDLE_BUCKET is required when CONVERSION_CURRENT_KEY is set'
        )
    endpoint_url = explicit_endpoint or (os.getenv('REC_S3_ENDPOINT_URL') or '').strip() or None
    refresh_seconds = float(os.getenv('CONVERSION_BUNDLE_REFRESH_SECONDS', '5'))
    return bucket, current_key, endpoint_url, refresh_seconds


@asynccontextmanager
async def conversion_resources(app):
    state = app.state
    state.conversion_pool = None
    state.conversion_conflicts_total = 0
    bootstrap = os.getenv('KAFKA_BOOTSTRAP_SERVERS', '').strip()
    state.publish_feedback = create_kafka_feedback_publisher(bootstrap) if bootstrap else None

    async with AsyncExitStack() as stack:
        s3_config = _s3_bundle_config()
        if s3_config is not None:
            bucket, current_key, endpoint_url, refresh_seconds = s3_config
            storage = stack.enter_context(ExitStack())
            store_lock = Lock()
            bundle_store = None

            def read_object(name):
                nonlocal bundle_store
                with store_lock:
                    if bundle_store is None:
                        s3 = boto3.client(
                            's3', endpoint_url=endpoint_url,
                            config=Config(connect_timeout=1, read_timeout=2, retries={'total_max_attempts': 1}),
                        )
                        storage.callback(s3.close)
                        bundle_store = BundleStorage(s3, bucket)
                    return bundle_store.read_object(name)

            bundles = RequestBundles(
                current_key,
                read_object,
                load_conversion_assets,
                parse_version=ConversionBundleVersion.from_current,
                version_label=lambda version: version.conversion_model_version,
            )
            await stack.enter_async_context(bundles.serving(refresh_seconds))
            state.conversion_models = S3ModelLoader(bundles)
        else:
            state.conversion_models = ModelLoader(os.getenv('CONVERSION_MODEL_DIR'))

        dsn = os.getenv('CONVERSION_DATABASE_DSN')
        if dsn and not bootstrap:
            logger.warning('conversion feedback unavailable: KAFKA_BOOTSTRAP_SERVERS is not configured')
        if dsn:
            await state.conversion_models.get()
            try:
                max_pool = int(os.getenv('CONVERSION_DB_POOL_MAX', '4'))
                min_pool = min(int(os.getenv('CONVERSION_DB_POOL_MIN', '2')), max_pool)
                state.conversion_pool = AsyncConnectionPool(
                    dsn, min_size=min_pool, max_size=max_pool,
                    timeout=2, check=AsyncConnectionPool.check_connection,
                    max_idle=60, reconnect_timeout=10,
                    kwargs={'autocommit': True, 'connect_timeout': 2,
                            'target_session_attrs': 'read-write',
                            'keepalives': 1, 'keepalives_idle': 15,
                            'keepalives_interval': 5, 'keepalives_count': 3},
                    open=False,
                )
                await state.conversion_pool.open(wait=False)
            except (DatabaseError, ValueError, OSError) as exc:
                if state.conversion_pool is not None:
                    await state.conversion_pool.close()
                state.conversion_pool = None
                logger.warning('conversion database unavailable reason=%s', type(exc).__name__)
        recovery = None
        if state.conversion_pool is not None and state.publish_feedback is not None:
            recovery = asyncio.create_task(
                feedback_recovery(state.conversion_pool, state.publish_feedback),
                name='conversion-feedback-recovery',
            )
        try:
            yield
        finally:
            if recovery is not None:
                recovery.cancel()
                await asyncio.gather(recovery, return_exceptions=True)
            if state.conversion_pool is not None:
                await state.conversion_pool.close()
