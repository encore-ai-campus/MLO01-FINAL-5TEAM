"""로컬 워커가 DB에 커밋된 담기를 Redis에 반영한다."""
import math
import os
from datetime import datetime, timezone as dt_timezone
from functools import lru_cache

from django.db import connection, transaction
from django.db.models import Exists, OuterRef
from django.utils import timezone
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from .models import Cart, CartAction, CartLine

# Stable two-int PostgreSQL advisory key ("TEAM", "CART"), shared by every
# worker and restorer connected to the same application database.
PROJECTION_LOCK_KEY = (0x5445414D, 0x43415254)


class ProjectionBusy(RuntimeError):
    """Another worker or restorer owns an incompatible projection lock."""


def _try_projection_lock(*, shared):
    if not connection.in_atomic_block:
        raise RuntimeError("Projection locks require an active transaction")
    sql = (
        "SELECT pg_try_advisory_xact_lock_shared(%s, %s)"
        if shared else "SELECT pg_try_advisory_xact_lock(%s, %s)"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, PROJECTION_LOCK_KEY)
        return cursor.fetchone()[0]


# 같은 행동 ID를 다시 받으면 처음 기록한 시각을 반환한다.
APPLY_EVENT = """
if redis.call('GET', KEYS[3]) ~= '0004' then return false end
local seen = redis.call('HGET', KEYS[1], ARGV[1])
if seen then return seen end
local clock = redis.call('TIME')
local stamp = clock[1] .. '.' .. string.format('%06d', tonumber(clock[2]))
if ARGV[2] == 'clear' then
  redis.call('DEL', KEYS[2])
else
  local delta = tonumber(ARGV[4])
  if delta ~= 0 then
    local next_val = redis.call('HINCRBY', KEYS[2], ARGV[3], delta)
    if next_val == 0 then
      redis.call('HDEL', KEYS[2], ARGV[3])
    end
  end
end
redis.call('HSET', KEYS[1], ARGV[1], stamp)
return stamp
"""


@lru_cache(maxsize=1)
def redis_client():
    options = {}
    for option, name, default in (
        ('socket_connect_timeout', 'REDIS_CONNECT_TIMEOUT_S', '1'),
        ('socket_timeout', 'REDIS_SOCKET_TIMEOUT_S', '1'),
        ('health_check_interval', 'REDIS_HEALTH_CHECK_INTERVAL_S', '15'),
    ):
        value = float(os.getenv(name, default))
        if not math.isfinite(value) or value <= 0:
            raise ValueError(f'{name} must be finite and positive')
        options[option] = value
    return Redis.from_url(
        os.environ.get("REDIS_URL", "redis://redis:6379/0"),
        decode_responses=True, socket_keepalive=True,
        retry=Retry(NoBackoff(), 0), **options,
    )


def redis_keys(cart_id):
    prefix = f"rec:cart:{{{cart_id}}}"
    return f"{prefix}:events", f"{prefix}:counts"


def version_key_for(cart_id):
    return f"rec:cart:{{{cart_id}}}:projection-version"


def stamp_datetime(value):
    seconds, microseconds = value.split(".")
    return datetime.fromtimestamp(int(seconds), dt_timezone.utc).replace(microsecond=int(microseconds))


def restore_projection(client, action, seen_key, counts_key, version_key):
    # The signed guest UUID and Redis keys can outlive an archived sample cart.
    # Lock the active cart while reading its quantities and outbox together.
    Cart.objects.select_for_update().get(pk=action.cart_id)
    actions = CartAction.objects.filter(cart_id=action.cart_id)
    waiting = actions.filter(delivery_status="pending").exclude(pk=action.pk)
    applied = actions.filter(delivery_status="applied").order_by("confirmed_at", "pk")
    if waiting.filter(action_type="clear").exists():
        # A queued clear records one total delta for the whole cart. Replay the
        # confirmed changes to recover its per-product contents before the clear.
        quantities = {}
        for kind, product_id, delta in applied.values_list("action_type", "product_id", "quantity_delta"):
            if kind == "clear":
                quantities.clear()
            else:
                quantities[product_id] = quantities.get(product_id, 0) + delta
        if action.action_type == "clear":
            quantities.clear()
        else:
            quantities[action.product_id] = quantities.get(action.product_id, 0) + action.quantity_delta
    else:
        quantities = dict(CartLine.objects.filter(cart_id=action.cart_id).values_list("product_id", "quantity"))
        for product_id, delta in waiting.values_list("product_id", "quantity_delta"):
            quantities[product_id] = quantities.get(product_id, 0) - delta

    quantities = {str(product_id): quantity for product_id, quantity in quantities.items() if quantity}
    receipts = {
        str(event_id): f"{int(when.timestamp())}.{when.microsecond:06d}"
        for event_id, when in applied.values_list("event_id", "applied_at") if when is not None
    }
    # A legacy worker may already have written the numeric action to Redis,
    # then lost the DB acknowledgement. Retain that receipt if its counts agree.
    event_key = str(action.event_id)
    stamp = client.hget(seen_key, event_key)
    if stamp is None or client.hgetall(counts_key) != {key: str(n) for key, n in quantities.items()}:
        seconds, micros = client.time()
        stamp = f"{seconds}.{micros:06d}"
    receipts[event_key] = stamp
    with client.pipeline(transaction=True) as pipe:
        pipe.delete(seen_key, counts_key)
        if quantities:
            pipe.hset(counts_key, mapping=quantities)
        pipe.hset(seen_key, mapping=receipts)
        pipe.set(version_key, "0004")
        pipe.execute()
    return stamp


def apply_to_redis(action, *, client=None):
    seen, counts = redis_keys(action.cart_id)
    version_key = version_key_for(action.cart_id)
    store = client if client is not None else redis_client()
    value = store.eval(
        APPLY_EVENT,
        3,
        seen,
        counts,
        version_key,
        str(action.event_id),
        action.action_type,
        str(action.product_id) if action.product_id is not None else "",
        str(action.quantity_delta),
    )
    if value is None:
        value = restore_projection(store, action, seen, counts, version_key)
    return stamp_datetime(value)


@transaction.atomic
def restore_redis_from_db(*, client=None):
    """같은 시점의 PostgreSQL applied 행동만으로 장바구니 Redis를 복원한다."""
    if not _try_projection_lock(shared=False):
        raise ProjectionBusy(
            "다른 장바구니 워커 또는 복원이 실행 중입니다. 기존 작업이 끝난 뒤 다시 복원해 주세요."
        )
    store = client if client is not None else redis_client()
    applied = list(CartAction.objects.filter(delivery_status="applied").order_by("pk"))
    stale_keys = list(store.scan_iter(match="rec:cart:*"))
    # Queue the whole restoration before EXEC. A lost connection before EXEC
    # leaves the previous projection; after EXEC it leaves the complete rebuild.
    with store.pipeline(transaction=True) as pipe:
        if stale_keys:
            pipe.delete(*stale_keys)
        seeded_carts = set()
        for action in applied:
            version_key = version_key_for(action.cart_id)
            if action.cart_id not in seeded_carts:
                pipe.set(version_key, "0004")
                seeded_carts.add(action.cart_id)
            seen, counts = redis_keys(action.cart_id)
            pipe.eval(
                APPLY_EVENT, 3, seen, counts, version_key, str(action.event_id),
                action.action_type, str(action.product_id) if action.product_id is not None else "",
                str(action.quantity_delta),
            )
        pipe.execute()
    return len(applied)


@transaction.atomic
def process_one():
    if not _try_projection_lock(shared=True):
        return False
    earlier_pending = CartAction.objects.filter(
        cart_id=OuterRef("cart_id"), pk__lt=OuterRef("pk"), delivery_status="pending",
    )
    action = (
        CartAction.objects.select_for_update(skip_locked=True)
        .filter(~Exists(earlier_pending), delivery_status="pending", eligible_at__lte=timezone.now())
        .order_by("pk").first()
    )
    if action is None:
        return False
    applied_at = apply_to_redis(action)
    action.applied_at = applied_at
    action.confirmed_at = timezone.now()
    action.delivery_status = "applied"
    action.save(update_fields=["applied_at", "confirmed_at", "delivery_status"])
    return True
