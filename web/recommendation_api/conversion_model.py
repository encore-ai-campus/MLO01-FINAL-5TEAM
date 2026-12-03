"""Verify a conversion bundle (or legacy handoff) and open its database pool."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import logging
import os
from pathlib import Path
import re
from time import monotonic

from psycopg import Error as DatabaseError
from psycopg_pool import AsyncConnectionPool

from conversion_predictions import create_kafka_feedback_publisher, feedback_recovery


logger = logging.getLogger('uvicorn.error')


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
        if receipt.get('feature_version') != 'sequence-input-v1' or model.model_format != MODEL_FORMAT:
            raise ValueError('Unsupported conversion model or feature version')
        for size in range(1, HISTORY_SIZE + 1):
            possible_inputs(size)
        return cls(model, version, receipt['feature_version'])

    @classmethod
    def load_bundle(cls, directory):
        from ml.conversion_model.models.logistic.bundle_registry import ServingBundle
        from ml.conversion_model.models.logistic.features import HISTORY_SIZE, possible_inputs
        from ml.conversion_model.models.logistic.model import COUPON_MIN, COUPON_MAX

        pointer = json.loads((directory / 'current.json').read_bytes())
        if not isinstance(pointer, dict):
            raise ValueError('Expected a conversion current version object')
        version = pointer.get('conversion_model_version')
        if not isinstance(version, str) or not re.fullmatch(r'conversion-\d{4}\.\d{2}\.\d{2}-[1-9]\d*', version):
            raise ValueError('Invalid conversion deployment version')
        key = pointer.get('bundle_key')
        if not isinstance(key, str) or key.rsplit('/', 1)[-1] != 'purchase.json':
            raise ValueError('Expected the conversion purchase.json bundle')
        # Deployment stages these two verified originals together. Never resolve
        # the remote object key as a local filesystem path.
        payload = (directory / 'purchase.json').read_bytes()
        checksum = sha256(payload).hexdigest()
        if checksum != pointer.get('bundle_sha256'):
            raise ValueError('Conversion bundle checksum mismatch')
        bundle = ServingBundle(payload)
        expected = {'input_version': 'sequence-input-v1', 'coupon': [COUPON_MIN, COUPON_MAX]}
        if bundle.input_version != expected['input_version'] or pointer.get('settings') != expected:
            raise ValueError('Conversion bundle input or coupon settings mismatch')
        bundle.deploy_version = version
        for size in range(1, HISTORY_SIZE + 1):
            possible_inputs(size)
        return cls(BundleScorer(bundle), version, bundle.input_version, checksum)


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


@asynccontextmanager
async def conversion_resources(app):
    state = app.state
    state.conversion_models = ModelLoader(os.getenv('CONVERSION_MODEL_DIR'))
    state.conversion_pool = None
    state.conversion_conflicts_total = 0
    bootstrap = os.getenv('KAFKA_BOOTSTRAP_SERVERS', '').strip()
    state.publish_feedback = create_kafka_feedback_publisher(bootstrap) if bootstrap else None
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
