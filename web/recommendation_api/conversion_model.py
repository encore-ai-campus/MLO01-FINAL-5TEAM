"""Load the small handoff model and open the independent prediction database pool."""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
import logging
import os
from pathlib import Path
from time import monotonic

from psycopg import Error as DatabaseError
from psycopg_pool import AsyncConnectionPool

from conversion_predictions import create_kafka_feedback_publisher


logger = logging.getLogger('uvicorn.error')


@dataclass(frozen=True)
class ConversionModel:
    scorer: object
    version: str
    input_version: str

    @classmethod
    def load(cls, directory):
        # Use the same scorer, feature order and validation as the ML handoff.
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
    bootstrap = os.getenv('KAFKA_BOOTSTRAP_SERVERS')
    state.publish_feedback = create_kafka_feedback_publisher(bootstrap) if bootstrap else None
    dsn = os.getenv('CONVERSION_DATABASE_DSN')
    if dsn:
        await state.conversion_models.get()
        try:
            max_pool = int(os.getenv('CONVERSION_DB_POOL_MAX', '16'))
            min_pool = min(int(os.getenv('CONVERSION_DB_POOL_MIN', '2')), max_pool)
            state.conversion_pool = AsyncConnectionPool(
                dsn, min_size=min_pool, max_size=max_pool,
                timeout=2, kwargs={'autocommit': True, 'connect_timeout': 2},
                open=False,
            )
            await state.conversion_pool.open(wait=False)
        except (DatabaseError, ValueError, OSError) as exc:
            if state.conversion_pool is not None:
                await state.conversion_pool.close()
            state.conversion_pool = None
            logger.warning('conversion database unavailable reason=%s', type(exc).__name__)
    try:
        yield
    finally:
        if state.conversion_pool is not None:
            await state.conversion_pool.close()
