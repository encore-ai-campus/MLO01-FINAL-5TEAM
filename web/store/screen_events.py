"""화면 행동을 브라우저 세션 값으로 발행하고 Kafka가 확인한 위치를 반환한다."""
import json
import logging
from contextvars import Context, ContextVar
import os
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextlib import contextmanager
from datetime import datetime, timezone
from contextlib import suppress
from threading import BoundedSemaphore, Lock
from time import monotonic, perf_counter
from uuid import UUID, uuid4

from django.db import DatabaseError, InterfaceError, close_old_connections, connection, transaction
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
from kafka import KafkaConsumer, KafkaProducer, TopicPartition
from kafka.errors import KafkaError, KafkaTimeoutError
from redis.exceptions import ConnectionError as RedisConnectionError, RedisError, TimeoutError as RedisTimeoutError

from .catalog_history import cards_for_product_ids
from .db_retry import run_db_retry
from .failure_log import Failure
from .models import CartAction
from .projection import redis_client
from .accounts import account_unavailable, realtime_allowed, analysis_user_id
from .replay_clock import ReplayClockUnavailable, read_clock, transient_redis
from .views import api_error, cart_db_unavailable, guest_id


SESSION_COOKIE = "web_session_id"
# 브라우저 대기열의 최대 수명 동안 여러 Django 프로세스가 같은 원본을 사용한다.
RETRY_SECONDS = 600
PUBLISH_LEASE_MS = 10_000
RESPONSE_SECONDS = 2
DELIVERY_SECONDS = 3
VIEW_DELIVERY_SECONDS = 5
# The browser stops waiting at 6s. Reserve time for persisting the receipt
# and returning it, without extending admission or catalog lookup deadlines.
VIEW_RECEIPT_SECONDS = DELIVERY_SECONDS + 0.5
VIEW_RESPONSE_LIMIT = 5.5
PUBLISH_WORKERS = max(1, int(os.environ.get("BEHAVIOR_PUBLISH_WORKERS", "32")))
_slots = BoundedSemaphore(PUBLISH_WORKERS)
_workers = ThreadPoolExecutor(max_workers=PUBLISH_WORKERS, thread_name_prefix="screen-behavior")
# Django connections are thread-local. Keep catalog readers independent of
# the much larger set of workers waiting for Kafka acknowledgements.
_view_reads = ThreadPoolExecutor(max_workers=2, thread_name_prefix="view-catalog")
_producer_lock = Lock()

REDIS_LIMITS = f"local retention = {RETRY_SECONDS}\nlocal lease = {PUBLISH_LEASE_MS}\n"
REDIS_NOW_MS = REDIS_LIMITS + """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
"""
PIN_MESSAGE = REDIS_NOW_MS + """
local wire = redis.call('HGET', KEYS[1], 'wire')
if not wire then
    wire = ARGV[1]
    redis.call('HSET', KEYS[1], 'wire', wire)
    redis.call('EXPIRE', KEYS[1], retention)
end
local ack = redis.call('HGET', KEYS[1], 'ack')
if ack or wire ~= ARGV[1] then return {wire, ack} end
local expires = tonumber(redis.call('HGET', KEYS[1], 'lease_until') or '0')
if expires > now then
    if redis.call('HGET', KEYS[1], 'owner') == ARGV[2] then return {wire, false} end
    return {wire, 'busy'}
end
redis.call('HSET', KEYS[1], 'owner', ARGV[2], 'lease_until', now + lease)
if redis.call('PTTL', KEYS[1]) < lease then redis.call('PEXPIRE', KEYS[1], lease) end
return {wire, false}
"""
SAVE_ACK = REDIS_NOW_MS + """
if redis.call('HGET', KEYS[1], 'ack') == ARGV[2] then return ARGV[2] end
if redis.call('HGET', KEYS[1], 'owner') ~= ARGV[1] then return false end
if tonumber(redis.call('HGET', KEYS[1], 'lease_until') or '0') <= now then return false end
redis.call('HSET', KEYS[1], 'ack', ARGV[2])
redis.call('HDEL', KEYS[1], 'owner', 'lease_until')
redis.call('EXPIRE', KEYS[1], retention)
return ARGV[2]
"""


class ScreenUnavailable(Exception):
    pass


class BehaviorDeadline(ScreenUnavailable):
    pass


_log = logging.getLogger(__name__)
_progress = ContextVar("behavior_progress", default=None)


def _stage(name):
    trace = _progress.get()
    if trace is not None:
        trace["stage"] = name


def _failure_reason(error, stage):
    if isinstance(error, (BehaviorDeadline, FutureTimeout)):
        return "deadline"
    if isinstance(error, RedisError) or isinstance(error.__cause__, RedisError):
        return "redis"
    if isinstance(error, KafkaError):
        return "kafka"
    if isinstance(error, (DatabaseError, InterfaceError)):
        return "database"
    if isinstance(error, ReplayClockUnavailable):
        return "clock"
    return {"admission": "capacity", "redis_pin": "busy", "redis_ack": "ack_missing"}.get(stage, "unavailable")


def record_purchase_failure(error, payload, acknowledged):
    trace = _progress.get()
    if trace is not None:
        _record_failure(error, "purchase", payload, trace, acknowledged)


def _record_failure(error, kind, payload, trace, acknowledged=None):
    if trace.get("logged"):
        return
    trace["logged"] = True
    stage = trace["stage"]
    if kind == "purchase":
        Failure(kind, 503, payload["checkout_id"], trace["started"]).log(_log, stage, error,
                reason=_failure_reason(error, stage), checkout_id=payload["checkout_id"],
                acknowledged=acknowledged, total=len(payload["items"]))
        return
    _log.warning(
        "behavior_failed status=503 kind=%s stage=%s reason=%s error=%s event_id=%s elapsed_ms=%d sqlstate=%s",
        kind, stage, _failure_reason(error, stage), type(error).__name__,
        payload.get("event_id", "-"), round((monotonic() - trace["start"]) * 1000),
        getattr(error.__cause__, "sqlstate", None) or "-",
    )


def _run_with_trace(trace, *args):
    _progress.set(trace)
    return publish_in_worker(*args)


def valid_uuid4(value):
    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        identifier = UUID(value)
    except ValueError:
        return False
    return identifier.version == 4 and str(identifier) == value


def page_session_id(request):
    value = request.COOKIES.get(SESSION_COOKIE)
    return value if valid_uuid4(value) else str(uuid4())


def wire_time(at):
    return at.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


_clients = {}
_retire = ThreadPoolExecutor(max_workers=1, thread_name_prefix='view-retire')


def _create_producer(view=False):
    servers = os.environ.get("KAFKA_BOOTSTRAP_SERVERS")
    if not servers:
        raise ScreenUnavailable
    # Bound a stalled connection, not the overall idempotent delivery window.
    timeout_ms = 4000 if view else 1500
    if view and os.getenv("SCREEN_BEHAVIOR_SCOPE") == "live" and os.getenv("LIVE_VIEW_RECEIPT_LOOKUP") == "1":
        timeout_ms = 600
    return KafkaProducer(
        bootstrap_servers=servers, client_id="django-screen",
        acks="all", enable_idempotence=True, allow_auto_create_topics=False,
        linger_ms=max(0, int(os.environ.get("KAFKA_PRODUCER_LINGER_MS", "5"))),
        batch_size=max(1024, int(os.environ.get("KAFKA_PRODUCER_BATCH_SIZE", "65536"))),
        api_version_auto_timeout_ms=1000, max_block_ms=1000, request_timeout_ms=timeout_ms,
        delivery_timeout_ms=(VIEW_DELIVERY_SECONDS if view else DELIVERY_SECONDS) * 1000,
    )


def behavior_producer(*, view=False):
    with _producer_lock:
        if view not in _clients:
            _clients[view] = [_create_producer(view), 0]
        return _clients[view][0]


def _drain(producer):
    with suppress(KafkaError, OSError):
        producer.close(timeout=VIEW_DELIVERY_SECONDS + 1)


def _view_result(producer, success, *, stalled=False):
    with _producer_lock:
        slot = _clients.get(True)
        if not slot or slot[0] is not producer:
            return
        slot[1] = 0 if success else slot[1] + 1
        if slot[1] < 2 and not stalled:
            return
        del _clients[True]
    logging.getLogger(__name__).warning("stage=kafka_ack operation=rotate_view_producer")
    _retire.submit(_drain, producer)


_probe_worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="live-ack-probe")
_probe_slot = BoundedSemaphore(1)


def _probe_receipt(value, end):
    # Reuse the exact wire/key match and read_committed isolation of browser retries.
    # No queued lookups, including when consumer metadata discovery hangs.
    if not _probe_slot.acquire(blocking=False):
        return None
    try:
        wire = value.decode()
        task = _probe_worker.submit(find_live_view, json.loads(wire), wire, end)
    except Exception:
        _probe_slot.release()
        raise
    task.add_done_callback(lambda _: _probe_slot.release())
    try:
        return task.result(timeout=max(0, end - monotonic()))
    except (FutureTimeout, ScreenUnavailable, KafkaError, OSError):
        return None


def _view_ack(producer, delivery, value):
    end = monotonic() + VIEW_DELIVERY_SECONDS
    try:
        return delivery.get(timeout=0.8)
    except KafkaTimeoutError:
        if delivery.is_done:
            raise
    # A lost request and a lost reply can both leave the producer stuck.
    # Rotate only on terminal failure, even if readback already succeeded.
    # A late successful ACK leaves the existing producer in service.
    delivery.add_errback(lambda error: _view_result(producer, False, stalled=True))
    record = _probe_receipt(value, min(end, monotonic() + 0.65))
    if record is not None:
        _log.info("stage=kafka_ack operation=confirmed_by_readback")
        return record
    # Unavailable or inconclusive readback: wait only for the original send.
    return delivery.get(timeout=max(0, end - monotonic()))


def _send_once(producer, topic, key, value, kind):
    try:
        _stage("kafka_send")
        delivery = producer.send(topic, key=key, value=value)
        _stage("kafka_ack")
        if kind == "view" and topic == "rec_behavior_live" and os.getenv("LIVE_VIEW_RECEIPT_LOOKUP") == "1":
            record = _view_ack(producer, delivery, value)
        else:
            record = delivery.get(timeout=VIEW_DELIVERY_SECONDS if kind == "view" else DELIVERY_SECONDS)
    except KafkaTimeoutError:
        if kind == "view":
            _view_result(producer, False)
        # The first send may yet commit. Leave ownership and receipt recovery intact.
        raise
    if kind == "view":
        _view_result(producer, True)
    return record


def valid_view(payload):
    if not isinstance(payload, dict) or payload.keys() != {"event_id", "sequence", "product_id", "raw_session_id"}:
        return False
    event_id = payload["event_id"]
    product_id = payload["product_id"]
    return (
        isinstance(event_id, str) and event_id.startswith("web:") and valid_uuid4(event_id[4:])
        and type(payload["sequence"]) is int and 1 <= payload["sequence"] <= 2**53 - 1
        and isinstance(product_id, str) and 1 <= len(product_id) <= 19 and product_id.isascii()
        and product_id.isdecimal() and not product_id.startswith("0") and int(product_id) < 2**63
    )


def behavior_message(user_id, payload, clock, card, kind):
    occurred_at = wire_time(clock.at)
    return {
        "schema_version": "2", "event_id": payload["event_id"], "source": "web",
        "replay_run_id": clock.run_id, "event_type": kind, "sequence": payload["sequence"],
        "occurred_at": occurred_at, "replay_clock_at": occurred_at,
        "produced_at": wire_time(datetime.now(timezone.utc)), "source_file": None, "source_row": None,
        "user_id": user_id,
        "raw_session_id": payload["raw_session_id"], "product_id": card["id"],
        "category_id": card["category_id"], "category_code": card["category_code"] or None,
        "brand": card["brand"] or None, "price": card["source_price"],
    }


def remaining_seconds(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise BehaviorDeadline
    return seconds


@contextmanager
def bounded_reads(deadline):
    def bounded_read(execute, sql, params, many, context):
        remaining_ms = max(1, int(remaining_seconds(deadline) * 1000))
        if connection.vendor == "postgresql":
            with transaction.atomic(savepoint=False):
                execute("SELECT set_config('statement_timeout', %s, true)", [f"{remaining_ms}ms"], False, context)
                return execute(sql, params, many, context)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(bounded_read):
        yield


def purchase_eval(store, script, args, deadline):
    """Only retry an idempotent Redis transition, never the Kafka send itself."""
    try:
        return store.eval(script, *args)
    except (RedisConnectionError, RedisTimeoutError):
        remaining_seconds(deadline)
        return store.eval(script, *args)


def _read_view(at, pid, deadline):
    remaining_seconds(deadline)
    close_old_connections()
    try:
        def lookup():
            return cards_for_product_ids(at, [pid]).get(pid)
        return run_db_retry(lookup, deadline=deadline, retry_delays=(0.05,))
    finally:
        close_old_connections()


def _event_product(kind, at, pid, deadline):
    _stage("catalog")
    if kind != "view":
        with bounded_reads(deadline):
            return cards_for_product_ids(at, [pid]).get(pid)
    budget = remaining_seconds(deadline)
    pending = _view_reads.submit(_read_view, at, pid, deadline)
    try:
        return pending.result(timeout=budget)
    except FutureTimeout:
        pending.cancel()
        raise


def connect_before_send(store, key, owner, deadline, view=False):
    try:
        producer = behavior_producer(view=view)
        remaining_seconds(deadline)
        return producer
    except (KafkaError, ScreenUnavailable):
        # send() has not yet been called. Never release an ambiguous in-flight send.
        store.eval("""
            if redis.call('HGET', KEYS[1], 'owner') == ARGV[1] then
                redis.call('HDEL', KEYS[1], 'owner', 'lease_until')
            end
        """, 1, key, owner)
        raise


_receipt_reads = BoundedSemaphore(2)
RECOVER_VIEW = REDIS_LIMITS + """
if redis.call('HGET', KEYS[1], 'wire') ~= ARGV[1] then return false end
local ack = redis.call('HGET', KEYS[1], 'ack')
if ack then return ack end
redis.call('HSET', KEYS[1], 'ack', ARGV[2])
redis.call('HDEL', KEYS[1], 'owner', 'lease_until')
redis.call('EXPIRE', KEYS[1], retention)
return ARGV[2]
"""


def find_live_view(message, wire, deadline):
    """Read only the retry window. Incomplete reads must never authorize a resend."""
    topic = "rec_behavior_live"
    servers = os.environ.get("KAFKA_BOOTSTRAP_SERVERS")
    if not servers or not _receipt_reads.acquire(timeout=min(0.55, remaining_seconds(deadline))):
        raise ScreenUnavailable
    try:
        remaining_seconds(deadline)
        reader = KafkaConsumer(
            bootstrap_servers=servers, client_id="django-view-receipt",
            group_id=None, enable_auto_commit=False, allow_auto_create_topics=False,
            auto_offset_reset="none", isolation_level="read_committed",
            api_version_auto_timeout_ms=500, request_timeout_ms=800,
            fetch_max_wait_ms=50, max_poll_records=256, fetch_max_bytes=2**20,
        )
        try:
            return _lookup_view(reader, topic, message, wire, deadline)
        finally:
            reader.close(autocommit=False, timeout_ms=100)
    finally:
        _receipt_reads.release()


def _lookup_view(reader, topic, message, wire, deadline):
    ids = reader.partitions_for_topic(topic)
    if not ids:
        raise ScreenUnavailable
    parts = [TopicPartition(topic, i) for i in ids]
    # A live event is timestamped before publication. Include clock skew.
    produced = datetime.fromisoformat(message["produced_at"].replace("Z", "+00:00"))
    since = int(produced.timestamp() * 1000) - 5000
    ends = reader.end_offsets(parts)
    starts = reader.offsets_for_times({p: since for p in parts})
    if set(ends) != set(parts) or set(starts) != set(parts):
        raise ScreenUnavailable
    positions = {p: start.offset for p, start in starts.items()
                 if start is not None and start.offset < ends[p]}
    if not positions:
        return None
    reader.assign(list(positions))
    for p, offset in positions.items():
        reader.seek(p, offset)
    key, value = message["raw_session_id"].encode(), wire.encode()
    return _scan_receipts(reader, {p: ends[p] for p in positions}, key, value, deadline)


def _scan_receipts(reader, ends, key, value, deadline):
    while ends:
        timeout = min(150, max(1, int(remaining_seconds(deadline) * 1000)))
        for records in reader.poll(timeout_ms=timeout).values():
            match = next((rec for rec in records if rec.key == key and rec.value == value), None)
            if match is not None:
                return match
        for p in list(ends):
            if reader.position(p, timeout_ms=100) >= ends[p]:
                reader.pause(p)
                del ends[p]
    return None


def _recover_view(store, key, wire, message, deadline):
    _stage("kafka_receipt")
    existing = find_live_view(message, wire, deadline)
    if existing is None:
        return None
    receipt = dict(event_id=message["event_id"], sequence=message["sequence"],
                   replay_run_id=message["replay_run_id"], topic=existing.topic,
                   partition=existing.partition, offset=existing.offset)
    saved = _view_redis("view", deadline, store.eval, RECOVER_VIEW, 1, key, wire, json.dumps(receipt))
    if not saved:
        raise ScreenUnavailable
    return JsonResponse(json.loads(saved))


def _view_redis(kind, deadline, command, *args):
    # Only reads, same-owner lease, same receipt or retention refresh.
    # Never replay a Kafka send or a non-idempotent write.
    try:
        return command(*args)
    except (RedisConnectionError, RedisTimeoutError) as exc:
        if kind != "view" or not transient_redis(exc) or monotonic() >= deadline:
            raise
        _log.info("stage=%s operation=redis_retry", (_progress.get() or {}).get("stage"))
        return command(*args)


def _pin_action(store, kind, args, deadline):
    _stage("redis_pin")
    if kind == "purchase":
        return purchase_eval(store, PIN_MESSAGE, args, deadline)
    return _view_redis(kind, deadline, store.eval, PIN_MESSAGE, *args)


def publish_one(payload, user_id, clock, topic, store, deadline, kind, proposed_wire=None):
    # Keep the original namespace so a queued view and a new action cannot reuse an ID.
    key = f"web:view:{payload['raw_session_id']}:{payload['event_id']}"
    _stage("redis_read")
    wire, ack = _view_redis(kind, deadline, store.hmget, key, "wire", "ack")
    recover = (wire is not None and kind == "view" and topic == "rec_behavior_live"
               and os.getenv("LIVE_VIEW_RECEIPT_LOOKUP") == "1")
    if wire is None:
        wire = proposed_wire
        if wire is None:
            pid = payload["product_id"]
            card = _event_product(kind, clock.at, pid, deadline)
            if card is None:
                return api_error("해당 시점의 상품이 없습니다.", 404)
            if not card["category_id"] or card["source_price"] is None:
                return api_error("행동 기록에 필요한 상품 정보가 없습니다.", 422)
            wire = json.dumps(behavior_message(user_id, payload, clock, card, kind),
                              ensure_ascii=False, allow_nan=False)
    owner = uuid4().hex
    while True:
        message = json.loads(wire)
        if (message["event_type"] != kind or message["sequence"] != payload["sequence"]
                or message["product_id"] != payload["product_id"]
                or (proposed_wire is not None and wire != proposed_wire)):
            return api_error("다른 행동에 사용한 이벤트 ID입니다.", 409)
        if ack:
            return JsonResponse(json.loads(ack))
        if message["user_id"] is not None and message["user_id"] != user_id:
            return api_error("다른 로그인 세션에서 시작한 행동입니다.", 409)
        if clock.run_id != message["replay_run_id"]:
            return api_error("행동을 기록할 재생 실행이 변경되었습니다.", 409)
        recovered = _recover_view(store, key, wire, message, deadline) if recover else None
        if recovered is not None:
            return recovered
        remaining_seconds(deadline)
        pinned, result = _pin_action(store, kind, (1, key, wire, owner), deadline)
        if result == "busy":
            raise ScreenUnavailable
        if pinned == wire and result is None:
            break
        # 경합 중 먼저 고정된 본문과 수신 확인을 같은 검증 순서로 다시 읽는다.
        wire, ack = pinned, result
    _stage("kafka_connect")
    producer = connect_before_send(store, key, owner, deadline, view=kind == "view")
    record = _send_once(producer, topic, payload["raw_session_id"].encode(), wire.encode(), kind)
    receipt = {
        "event_id": message["event_id"], "sequence": message["sequence"], "replay_run_id": clock.run_id,
        "topic": record.topic, "partition": record.partition, "offset": record.offset,
    }
    args = (1, key, owner, json.dumps(receipt))
    _stage("redis_ack")
    acknowledged = (purchase_eval(store, SAVE_ACK, args, deadline) if kind == "purchase"
                    else _view_redis(kind, deadline + VIEW_RECEIPT_SECONDS, store.eval, SAVE_ACK, *args))
    if not acknowledged:
        raise ScreenUnavailable
    return JsonResponse(json.loads(acknowledged))


def publish_in_worker(kind, payload, user_id, guest, clock, topic, store, deadline):
    try:
        if kind == "purchase":
            from .payments import start_if_enabled
            pending = start_if_enabled(payload, guest, clock, user_id, topic)
            if pending is not None:
                return pending
            from .purchase import publish_purchase
            _stage("purchase")
            return publish_purchase(payload, user_id, guest, clock, topic, store, deadline)
        if kind == "cart":
            with bounded_reads(deadline):
                _stage("cart_lookup")
                committed = CartAction.objects.filter(
                    cart_id=guest, event_id=payload["event_id"][4:],
                    action_type="add", product_id=int(payload["product_id"]),
                ).exists()
            if not committed:
                return api_error("이 이벤트 ID로 저장한 장바구니 담기를 확인할 수 없습니다.", 409)
        response = publish_one(payload, user_id, clock, topic, store, deadline, kind)
        if response.status_code == 200:
            from .purchase import PURCHASE_SECONDS, purchase_marker
            _stage("redis_expire")
            _view_redis(kind, deadline + VIEW_RECEIPT_SECONDS, store.expire,
                        purchase_marker(payload["raw_session_id"], clock.run_id), PURCHASE_SECONDS)
        return response
    finally:
        # Django의 요청 종료 훅은 이 전용 스레드에서 연 DB 연결을 정리하지 않는다.
        close_old_connections()


def _wait_for_receipt(job, kind, deadline):
    try:
        return job.result(timeout=remaining_seconds(deadline))
    except FutureTimeout:
        trace = _progress.get()
        if job.done():
            return job.result()
        if kind != "view" or not trace:
            raise
        if trace["stage"] not in ("kafka_send", "kafka_ack", "redis_ack", "redis_expire"):
            raise
        # Wait on the original worker. Never send a second record on timeout.
        limit = min(deadline + VIEW_RECEIPT_SECONDS, trace["start"] + VIEW_RESPONSE_LIMIT)
        return job.result(timeout=remaining_seconds(limit))


def admit_behavior(request, payload, kind, guest):
    _stage("admission")
    if not _slots.acquire(blocking=False):
        raise ScreenUnavailable
    job = None
    try:
        deadline = monotonic() + RESPONSE_SECONDS
        _stage("redis_connect")
        store = redis_client()
        _stage("clock")
        clock = read_clock(request, client=store, retry_until=deadline if kind == "view" else None)
        topic = clock.behavior_topic
        if not realtime_allowed(request):
            topic = None
        _stage("identity")
        user_id = analysis_user_id(request)
        if kind == "purchase":
            from .coupon_wallet import owner_key
            payload = {**payload, "_owner": owner_key(request, payload["raw_session_id"])}
        remaining_seconds(deadline)
        _stage("worker_queue")
        job = _workers.submit(Context().run, _run_with_trace, _progress.get(), kind, payload,
                              user_id, guest, clock, topic, store, deadline)
        # 응답이 끝나도 실제 작업이 끝날 때까지 자리를 점유한다. 대기 작업이 쌓이지 않는다.
        job.add_done_callback(lambda _: _slots.release())
        return _wait_for_receipt(job, kind, deadline)
    finally:
        if job is None:
            _slots.release()


@require_POST
@never_cache
def record_behavior(request, kind="view"):
    if kind == "purchase" and "at" in request.GET:
        return api_error("과거 시각 화면에서는 구매할 수 없습니다. 현재 상품 화면을 열어 주세요.", 409)
    if request.content_type != "application/json":
        return api_error("JSON 형식으로 보내 주세요.", 415)
    try:
        payload = json.loads(request.body)
    except (ValueError, RecursionError):
        return api_error("행동 요청을 읽을 수 없습니다.", 400)
    if kind == "purchase":
        from .purchase import valid_purchase
        valid = valid_purchase(payload)
    else:
        valid = valid_view(payload)
    if not valid:
        return api_error("이벤트 ID, 순번, 상품과 수량을 확인해 주세요.", 400)
    cookie = request.COOKIES.get(SESSION_COOKIE)
    if not valid_uuid4(cookie):
        return api_error("화면 세션을 확인해 주세요.", 403)
    if payload["raw_session_id"] != f"web-{cookie}":
        # A previous purchase attempt may already have published some items.
        if kind == "purchase":
            return api_error("화면 세션을 확인해 주세요.", 403)
        return JsonResponse({"error": "화면 세션을 확인해 주세요.",
                             "code": "session_mismatch", "event_id": payload["event_id"]}, status=403)
    guest = guest_id(request) if kind != "view" else None
    if kind != "view" and guest is None:
        return api_error("상점 화면에서 손님 세션을 확인해 주세요.", 403)
    return _dispatch_behavior(request, payload, kind, guest)


def _dispatch_behavior(request, payload, kind, guest):
    trace = {"start": monotonic(), "started": perf_counter(), "stage": "account"}
    token = _progress.set(trace)
    try:
        if account_unavailable(request):
            raise ScreenUnavailable
        if kind != "purchase" and not realtime_allowed(request):
            return api_error("유효한 로그인 세션을 확인할 수 없습니다.", 409)
        return admit_behavior(request, payload, kind, guest)
    except (ScreenUnavailable, ReplayClockUnavailable, FutureTimeout, RedisError, KafkaError, DatabaseError, InterfaceError) as error:
        if isinstance(error, (DatabaseError, InterfaceError)) and not cart_db_unavailable(error):
            raise
        _record_failure(error, kind, payload, trace)
        if kind == "purchase":
            from .purchase import purchase_unavailable
            # Admission/deadline failures cannot safely inspect the still-running job's progress.
            return purchase_unavailable(payload)
        response = api_error("행동 전송을 확인하지 못했습니다. 같은 이벤트 ID로 다시 시도해 주세요.", 503)
        response["Retry-After"] = "1"
        return response
    finally:
        _progress.reset(token)
