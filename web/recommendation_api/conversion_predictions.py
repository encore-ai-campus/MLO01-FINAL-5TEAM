"""Accept one v2 prediction request and commit its original result exactly once."""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import re
from threading import Event as ThreadEvent, Lock, Thread
from time import monotonic
from typing import Annotated, Literal
from uuid import UUID, uuid4

from confluent_kafka import KafkaException
from fastapi import APIRouter, HTTPException, Request, Response
from psycopg import Error as DatabaseError
from psycopg.errors import UniqueViolation
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import PoolTimeout
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, model_validator

from pg_retry import database_connection, request_deadline, retry_database


router = APIRouter()
logger = logging.getLogger('uvicorn.error')
FEATURES = {'sequence_actions', 'same_product_view_run', 'product_switch_rate',
            'returned_to_product', 'last_pair', 'product_pattern'}
COMPARE = ('inputs', 'input_version', 'feature_revision', 'user_id', 'session_id', 'occurred_at')
RESPONSE = ('prediction_id', 'status', 'reason', 'purchase_probability', 'coupon_eligible',
            'conversion_model_version', 'input_version', 'feature_revision', 'model_format',
            'model_artifact_sha256', 'model_bundle_sha256', 'coupon_rule_version', 'label_version')
V1_TIMES = {
    'event_time_utc': 'occurred_at', 'replay_time_utc': 'replay_clock_at',
    'input_time_utc': 'input_occurred_at', 'produced_at_utc': 'produced_at',
}
LOAD_EVENT = re.compile(r'load:([A-Za-z0-9_.-]+):([0-9]+)')
REPLAY_EVENT = re.compile(r'(.+):([0-9]+)')


def normalize_message(body):
    if not isinstance(body, dict):
        raise ValueError('Expected a prediction request object')
    if body.get('schema_version') == '1':
        if any(name in body for name in V1_TIMES.values()):
            raise ValueError('Mixed prediction schema versions')
        normalized = {V1_TIMES.get(key, key): value for key, value in body.items()}
        return {**normalized, 'schema_version': '2'}
    if any(name in body for name in V1_TIMES):
        raise ValueError('Mixed prediction schema versions')
    return body


def db_text(value):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise ValueError('Expected nonempty text')
    value.encode('utf-8')
    return value


def wire_time(value):
    if not isinstance(value, str) or 'T' not in value:
        raise ValueError('Expected UTC timestamp')
    parsed = datetime.fromisoformat(value)
    if parsed.utcoffset() != timedelta(0) or parsed.microsecond % 1000:
        raise ValueError('Expected UTC timestamp with millisecond precision')
    return parsed


Text = Annotated[str, AfterValidator(db_text)]
Instant = Annotated[datetime, BeforeValidator(wire_time)]


class Event(BaseModel):
    model_config = ConfigDict(strict=True)
    schema_version: Literal['2']
    source: Literal['web', 'loadtest', 'replay', 'test']
    replay_run_id: Text | None
    user_id: Text | None
    raw_session_id: Text | None
    session_id: Text
    event_id: Text
    sequence: int = Field(ge=0, le=2**63 - 1)
    event_type: Literal['view', 'cart']
    occurred_at: Instant
    replay_clock_at: Instant
    produced_at: Instant

    @model_validator(mode='after')
    def check_source(self):
        if self.source == 'replay' and self.replay_run_id is None:
            raise ValueError('Replay requests need a run ID')
        if self.source in ('web', 'loadtest') and self.raw_session_id is None:
            raise ValueError('Screen requests need a raw session ID')
        return self


def web_uuid(value, prefix):
    if not value or not value.startswith(prefix):
        return False
    ident = value[len(prefix):]
    try:
        parsed = UUID(ident)
    except ValueError:
        return False
    return parsed.int != 0 and str(parsed) == ident.lower()


def valid_source_identity(fields):
    """Match the DE producer's event IDs, session keys and source-specific sequence."""
    source = fields['source']
    event_id, sid = fields['event_id'], fields['session_id']
    user, raw, sequence = fields['user_id'], fields['raw_session_id'], fields['sequence']
    if source == 'web':
        return (sequence >= 1 and web_uuid(event_id, 'web:') and web_uuid(sid, 'web:')
                and web_uuid(raw, 'web-') and (user is None or re.fullmatch(r'web-[0-9]+', user)))
    if source == 'loadtest':
        event, first = LOAD_EVENT.fullmatch(event_id), LOAD_EVENT.fullmatch(sid)
        return (event and first and first[1] == event[1] and (event[2].lstrip('0') or '0') == str(sequence)
                and re.fullmatch(rf'load-{re.escape(event[1])}-[0-9]+', raw or '')
                and re.fullmatch(r'load-[A-Za-z0-9_.-]+', user or ''))
    if source == 'replay':
        event = REPLAY_EVENT.fullmatch(event_id)
        return (event and event[2] == str(sequence) and REPLAY_EVENT.fullmatch(sid)
                and re.fullmatch(r'[0-9]+', user or ''))
    return source == 'test'


def optional(value, parse):
    try:
        return parse(value)
    except (ValueError, TypeError, OverflowError):
        return None


def captured_inputs(value):
    # Preserve available scalar fields even for an invalid input. Unstorable
    # values such as non-finite numbers or PostgreSQL's NUL character are omitted.
    if not isinstance(value, dict):
        return None
    fields = {}
    for key, item in value.items():
        if optional(key, db_text) is None:
            continue
        if isinstance(item, str):
            if '\x00' in item or optional(item, lambda s: s.encode('utf-8')) is None:
                continue
        elif item is not None and type(item) not in (bool, int) and not (
            isinstance(item, float) and math.isfinite(item)
        ):
            continue
        fields[key] = item
    return fields


def request_fields(body, event):
    return {
        **event.model_dump(exclude={'schema_version'}),
        'input_event_id': optional(body.get('input_event_id'), db_text),
        'input_occurred_at': optional(body.get('input_occurred_at'), wire_time),
        'input_version': optional(body.get('input_version'), db_text),
        'feature_revision': optional(body.get('feature_revision'), db_text),
        'inputs': captured_inputs(body.get('inputs')),
    }


def prediction(model, fields, raw_inputs):
    scorer = model.scorer
    row = {
        **fields, 'prediction_id': str(uuid4()), 'conversion_model_version': model.version,
        'model_format': scorer.model_format, 'model_artifact_sha256': scorer.artifact_sha256,
        'model_bundle_sha256': getattr(model, 'bundle_sha256', None), 'coupon_rule_version': 'coupon-v1', 'label_version': 'purchase-label-v3',
        'status': 'invalid_input', 'purchase_probability': None, 'coupon_eligible': False,
    }
    if fields['input_event_id'] != fields['event_id'] or fields['input_occurred_at'] != fields['occurred_at']:
        row['reason'] = 'input_event_mismatch'
    elif fields['input_version'] != model.input_version:
        row['reason'] = 'invalid_input_version'
    elif fields['feature_revision'] is None:
        row['reason'] = 'invalid_feature_revision'
    elif not isinstance(raw_inputs, dict) or set(raw_inputs) != FEATURES or set(fields['inputs']) != FEATURES:
        row['reason'] = 'invalid_input_fields'
    else:
        try:
            result = scorer.predict(fields['inputs'])
        except ValueError:
            row['reason'] = 'invalid_sequence_features'
        else:
            row.update(result, status='ok', reason=None)
    return row


_LOOKUP = """
    SELECT prediction_id, status, reason, purchase_probability, coupon_eligible,
           conversion_model_version, feature_revision, model_format, model_artifact_sha256,
           model_bundle_sha256, coupon_rule_version, label_version, inputs, input_version, user_id,
           session_id, occurred_at, source, replay_run_id, raw_session_id, event_id, sequence,
           event_type, replay_clock_at, produced_at, input_event_id, input_occurred_at,
           CASE WHEN coupon_claimed_at IS NULL THEN false ELSE NULL END AS coupon_shown,
           NULL::timestamptz AS coupon_shown_at, published_at
    FROM conversion.prediction
    WHERE source = %(source)s AND {run_predicate} AND event_id = %(event_id)s
"""
_PENDING = _LOOKUP.split('    WHERE source =', 1)[0].replace(
    'published_at\n', 'published_at, created_at\n'
) + """
    WHERE published_at IS NULL AND source <> 'test' AND created_at <= %s
    {after_predicate}
    ORDER BY created_at, prediction_id
    LIMIT 1 FOR UPDATE SKIP LOCKED
"""
_LOCK_FEEDBACK = """
    SELECT published_at FROM conversion.prediction
    WHERE prediction_id = %s
    FOR UPDATE
"""
_PUBLISHED = """
    UPDATE conversion.prediction SET published_at = clock_timestamp()
    WHERE prediction_id = %s AND published_at IS NULL
"""
_INSERT = """
    INSERT INTO conversion.prediction (
        prediction_id, source, replay_run_id, user_id, session_id, raw_session_id, event_id, sequence,
        event_type, occurred_at, replay_clock_at, produced_at, input_event_id, input_occurred_at,
        input_version, feature_revision, inputs, status, reason, purchase_probability, coupon_eligible,
        conversion_model_version, model_format, model_artifact_sha256, model_bundle_sha256,
        coupon_rule_version, label_version, coupon_shown
    ) VALUES (
        %(prediction_id)s, %(source)s, %(replay_run_id)s, %(user_id)s, %(session_id)s, %(raw_session_id)s,
        %(event_id)s, %(sequence)s, %(event_type)s, %(occurred_at)s, %(replay_clock_at)s, %(produced_at)s,
        %(input_event_id)s, %(input_occurred_at)s, %(input_version)s, %(feature_revision)s, %(inputs)s,
        %(status)s, %(reason)s, %(purchase_probability)s, %(coupon_eligible)s, %(conversion_model_version)s,
        %(model_format)s, %(model_artifact_sha256)s, %(model_bundle_sha256)s, %(coupon_rule_version)s,
        %(label_version)s, false
    )
    ON CONFLICT ON CONSTRAINT predictions_one_per_event DO NOTHING
    RETURNING prediction_id
"""
_CLAIM = """
    UPDATE conversion.prediction SET coupon_claimed_at = clock_timestamp(), coupon_shown = NULL
    WHERE prediction_id = %s
"""


async def stored(cursor, fields):
    # Both predicates match the nullable unique key and can use all columns of
    # its B-tree index, including for a prepared query with a generic plan.
    run_predicate = 'replay_run_id IS NULL' if fields['replay_run_id'] is None else 'replay_run_id = %(replay_run_id)s'
    await cursor.execute(_LOOKUP.format(run_predicate=run_predicate), fields)
    return await cursor.fetchone()


def _utc_ms(value):
    if isinstance(value, datetime):
        return value.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')
    return value


def feedback_key(row):
    return row['user_id'] if row['source'] == 'replay' else row['raw_session_id']


def feedback_message(row):
    prediction_id = str(row['prediction_id'])
    return {
        'schema_version': '2',
        'log_id': prediction_id,
        'log_type': 'prediction',
        'request_id': None,
        'source': row['source'],
        'replay_run_id': row['replay_run_id'],
        'occurred_at': _utc_ms(row['occurred_at']),
        'replay_clock_at': _utc_ms(row['replay_clock_at']),
        'produced_at': _utc_ms(row['produced_at']),
        'user_id': row['user_id'],
        'raw_session_id': row['raw_session_id'],
        'session_id': row['session_id'],
        'prediction_id': prediction_id,
        'event_id': row['event_id'],
        'sequence': row['sequence'],
        'event_type': row['event_type'],
        'input_event_id': row.get('input_event_id'),
        'input_occurred_at': _utc_ms(row.get('input_occurred_at')),
        'input_version': row['input_version'],
        'feature_revision': row['feature_revision'],
        'inputs': row['inputs'],
        'status': row['status'],
        'reason': row['reason'],
        'purchase_probability': row['purchase_probability'],
        'coupon_eligible': row['coupon_eligible'],
        'conversion_model_version': row['conversion_model_version'],
        'model_format': row['model_format'],
        'model_artifact_sha256': row['model_artifact_sha256'],
        'model_bundle_sha256': row['model_bundle_sha256'],
        'coupon_rule_version': row['coupon_rule_version'],
        'label_version': row['label_version'],
        'coupon_shown': row.get('coupon_shown', False),
        'coupon_shown_at': _utc_ms(row.get('coupon_shown_at')),
    }


def create_kafka_feedback_publisher(bootstrap_servers, *, producer_cls=None):
    """Build an async rec_feedback publisher backed by confluent-kafka (acks=all)."""
    if producer_cls is None:
        from confluent_kafka import Producer
        producer_cls = Producer
    producer = producer_cls({
        'bootstrap.servers': bootstrap_servers,
        'acks': 'all',
        'enable.idempotence': True,
        'client.id': 'rec-api-feedback',
        'linger.ms': 5,
    })
    lock = Lock()
    has_poll = callable(getattr(producer, 'poll', None))

    if has_poll:
        def _poll_loop():
            while True:
                producer.poll(0.01)

        Thread(target=_poll_loop, name='rec-feedback-poll', daemon=True).start()

    def _send_with_poll(topic, encoded_key, wire):
        done = ThreadEvent()
        delivery_error = []

        def on_delivery(err, _msg):
            if err is not None:
                delivery_error.append(err)
            done.set()

        deadline = monotonic() + 3.0
        while True:
            try:
                with lock:
                    producer.produce(topic, key=encoded_key, value=wire, on_delivery=on_delivery)
                break
            except BufferError:
                if monotonic() >= deadline:
                    raise OSError('Kafka feedback producer buffer full') from None
                producer.poll(0.01)
        remaining = max(0.0, deadline - monotonic())
        if not done.wait(remaining):
            raise OSError('Kafka feedback delivery timed out')
        if delivery_error:
            raise OSError(f'Kafka feedback delivery failed: {delivery_error[0]}')

    def _send_with_flush(topic, encoded_key, wire):
        delivery_error = []
        delivered = [False]

        def on_delivery(err, _msg):
            delivered[0] = True
            if err is not None:
                delivery_error.append(err)

        with lock:
            producer.produce(topic, key=encoded_key, value=wire, on_delivery=on_delivery)
            remaining = producer.flush(3.0)
        if delivery_error:
            raise OSError(f'Kafka feedback delivery failed: {delivery_error[0]}')
        if remaining or not delivered[0]:
            raise OSError('Kafka feedback delivery timed out')

    def _send(topic, key, wire):
        encoded_key = key.encode('utf-8') if isinstance(key, str) else key
        try:
            if has_poll:
                _send_with_poll(topic, encoded_key, wire)
            else:
                _send_with_flush(topic, encoded_key, wire)
        except (KafkaException, BufferError) as exc:
            # Synchronous enqueue failures use the same retry path as ACK failures.
            raise OSError('Kafka feedback enqueue failed') from exc

    async def publish(topic, key, message):
        wire = json.dumps(message, ensure_ascii=False, allow_nan=False).encode('utf-8')
        await asyncio.to_thread(_send, topic, key, wire)

    return publish


async def save(request, fields, raw_inputs, *, deadline=None):
    request.state.conversion_input_conflict = False
    state = request.app.state
    if state.conversion_pool is None:
        raise HTTPException(503, 'Conversion database unavailable')
    if deadline is None:
        deadline = request_deadline(request, 5)

    # A committed duplicate does not depend on the model loader. For a new
    # prediction, retain the first model (including None) across DB retries.
    not_loaded = object()
    model = not_loaded

    async def request_model():
        nonlocal model
        if model is not_loaded:
            model = await state.conversion_models.get()
        return model

    async def save_once():
        return await _save_prediction(request, fields, raw_inputs, request_model)

    feedback_row = await retry_database(save_once, deadline=deadline)
    if feedback_row['source'] != 'test' and feedback_row['published_at'] is None:
        await _publish_pending(state, feedback_row, deadline)
    return {key: feedback_row[key] for key in RESPONSE}


async def _publish_pending(state, row, deadline):
    # Prediction storage is already committed. Serialize only the delivery of
    # this ID, including across API processes and the SKIP LOCKED recovery scan.
    params = (row['prediction_id'],)
    acknowledged = False

    async def deliver():
        nonlocal acknowledged
        async with database_connection(state.conversion_pool) as conn, conn.transaction(), conn.cursor() as cur:
            await cur.execute(_LOCK_FEEDBACK, params)
            current = await cur.fetchone()
            if current is None:
                raise HTTPException(503, 'Prediction unavailable for feedback')
            if current[0] is not None:
                return
            if not acknowledged:
                publish = getattr(state, 'publish_feedback', None)
                if publish is None:
                    raise HTTPException(503, 'Prediction feedback publisher unavailable')
                await publish('rec_feedback', feedback_key(row), feedback_message(row))
                # Retry a failed marker write without another send in this request.
                # A crash before commit still requires downstream log_id deduplication.
                acknowledged = True
            await cur.execute(_PUBLISHED, params)

    await retry_database(deliver, deadline=deadline)


async def _save_prediction(request, fields, raw_inputs, request_model):
    state = request.app.state
    feedback_row = None
    async with database_connection(state.conversion_pool) as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        previous = await stored(cur, fields)
        if previous is None:
            if not valid_source_identity(fields):
                raise HTTPException(422, 'Invalid prediction source identifiers')
            model = await request_model()
            if model is None:
                raise HTTPException(503, 'Conversion model unavailable')
            row = {**prediction(model, fields, raw_inputs), 'coupon_shown': False,
                   'coupon_shown_at': None, 'published_at': None}
            inputs = Jsonb(row['inputs']) if row['inputs'] is not None else None
            await cur.execute(_INSERT, {**row, 'inputs': inputs})
            if await cur.fetchone() is not None:
                if row['coupon_eligible']:
                    try:
                        # Roll back just the failed claim. Keep the eligible prediction.
                        async with conn.transaction():
                            await cur.execute(_CLAIM, (row['prediction_id'],))
                        row['coupon_shown'] = None
                    except UniqueViolation as exc:
                        if exc.diag.constraint_name != 'predictions_one_coupon_per_session':
                            raise
                feedback_row = row
        if feedback_row is None:
            if previous is None:
                # READ COMMITTED sees the winner of a concurrent insert in a new statement.
                previous = await stored(cur, fields)
            changed = [key for key in COMPARE if key != 'inputs' and previous[key] != fields[key]]
            if json.dumps(previous['inputs'], sort_keys=True) != json.dumps(fields['inputs'], sort_keys=True):
                changed.append('inputs')
            if changed:
                request.state.conversion_input_conflict = True
                state.conversion_conflicts_total += 1
                logger.warning('conversion input_conflict request_id=%s fields=%s worker_total=%d',
                               request.state.request_id, ','.join(changed), state.conversion_conflicts_total)
            # The stored row includes the original envelope and coupon state at
            # commit time. A retry must never rebuild them from its new body.
            feedback_row = previous
    return feedback_row


@dataclass
class FeedbackRecoveryProgress:
    # Rotate through old rows across batches, including rows that failed to send.
    # The database remains the durable queue; a restart begins at its oldest row.
    after: tuple[datetime, str] | None = None
    cutoff: datetime | None = None


async def recover_feedback(pool, publish, *, min_age_seconds=5, limit=20, progress=None):
    """Republish committed rows without ACK markers, retaining failed rows.

    Each worker locks one row at a time; another worker skips it. The cursor
    moves past a failed row so an oversized record cannot starve later rows.
    At the end of a pass it wraps to retry failures with their original log IDs.
    """
    if progress is None:
        progress = FeedbackRecoveryProgress()
    if progress.cutoff is None:
        # New arrivals belong to the next pass, so a busy stream cannot prevent
        # us from returning to an older record once Kafka recovers.
        progress.cutoff = datetime.now(timezone.utc) - timedelta(seconds=min_age_seconds)
    cutoff = progress.cutoff
    recovered = 0
    for _ in range(limit):
        async with database_connection(pool) as conn, conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
            predicate = 'AND (created_at, prediction_id) > (%s, %s)' if progress.after else ''
            params = (cutoff, *progress.after) if progress.after else (cutoff,)
            await cur.execute(_PENDING.format(after_predicate=predicate), params)
            row = await cur.fetchone()
            if row is None:
                progress.after = None
                progress.cutoff = None
                break
            progress.after = (row['created_at'], row['prediction_id'])
            try:
                await publish('rec_feedback', feedback_key(row), feedback_message(row))
            except (KafkaException, OSError, ValueError, TypeError) as exc:
                logger.warning('conversion feedback deferred prediction_id=%s reason=%s',
                               row['prediction_id'], type(exc).__name__)
                continue
            await cur.execute(_PUBLISHED, (row['prediction_id'],))
        recovered += 1
    return recovered


async def feedback_recovery(pool, publish):
    progress = FeedbackRecoveryProgress()
    while True:
        try:
            recovered = await recover_feedback(pool, publish, progress=progress)
            if recovered:
                logger.info('conversion feedback recovered=%d', recovered)
        except (DatabaseError, PoolTimeout, TimeoutError, OSError, KafkaException) as exc:
            logger.warning('conversion feedback recovery unavailable reason=%s', type(exc).__name__)
        await asyncio.sleep(1)


@router.post('/internal/conversion-predictions')
async def predict_conversion(request: Request, response: Response):
    deadline = request_deadline(request, 5)
    try:
        async with asyncio.timeout_at(deadline):
            try:
                body = normalize_message(await request.json())
                event = Event.model_validate(body)
            except (ValidationError, ValueError, RecursionError) as exc:
                raise HTTPException(422, 'Invalid prediction request envelope') from exc
            fields = request_fields(body, event)
            result = await save(request, fields, body.get('inputs'), deadline=deadline)
            response.headers['X-Conversion-Input-Conflict'] = (
                'true' if request.state.conversion_input_conflict else 'false')
            return result
    except (DatabaseError, PoolTimeout, TimeoutError, OSError) as exc:
        logger.warning('conversion storage unavailable reason=%s', type(exc).__name__)
        raise HTTPException(503, 'Prediction storage temporarily unavailable') from exc
