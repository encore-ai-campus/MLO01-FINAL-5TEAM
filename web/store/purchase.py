"""분석 대상은 상품별 브로커 수신 위치를 확보한 뒤 구매 수량을 확정한다."""
import json
from contextlib import contextmanager
from hashlib import sha256
from uuid import uuid4

from django.core.serializers.json import DjangoJSONEncoder
from django.db import DatabaseError, InterfaceError, transaction
from django.db.models import Sum
from django.http import JsonResponse
from django.urls import reverse
from django.utils import timezone
from kafka.errors import KafkaError
from redis.exceptions import RedisError

from . import coupon_wallet
from .catalog_history import cards_for_product_ids
from .db_retry import run_db_retry
from .models import Cart, CartAction, CartLine
from .projection import redis_client
from .screen_events import (
    RETRY_SECONDS, ScreenUnavailable, behavior_message, publish_one,
    _stage, record_purchase_failure, purchase_eval, remaining_seconds, valid_uuid4, valid_view,
)
from .views import CART_PRODUCT_LIMIT, api_error, cart_db_unavailable


PURCHASE_SECONDS = 30 * 60
# Keep the original wire across queue expiry and explicit review. Do not
# extend the active cart lock when merely retaining a recovery snapshot.
SNAPSHOT_SECONDS = PURCHASE_SECONDS

# KEYS are the checkout, the guest's active cart checkout and one key per event.
# A single reservation prevents another tab/group from sending the same cart.
RESERVE = f"local snapshot_seconds = {SNAPSHOT_SECONDS}\n" + """
local signature = redis.call('HGET', KEYS[1], 'signature')
if signature and signature ~= ARGV[1] then return {'changed'} end
local done = redis.call('HGET', KEYS[1], 'completed')
if done then return {'done', done} end
local rejected = redis.call('HGET', KEYS[1], 'rejected')
if rejected then return {'rejected', rejected} end
if not signature and ARGV[2] == '' then return {'missing'} end
local token = redis.call('HGET', KEYS[1], 'token') or ARGV[3]
local first = ARGV[4] == 'cart' and 2 or 3
for i = first, #KEYS do
    local other = redis.call('GET', KEYS[i])
    if other and other ~= token then return {'reserved'} end
end
if signature and ARGV[2] == '' and ARGV[4] == 'cart' and not redis.call('GET', KEYS[2]) then
    return {'recheck', redis.call('HGET', KEYS[1], 'bundle')}
end
if not signature then
    redis.call('HSET', KEYS[1], 'signature', ARGV[1], 'bundle', ARGV[2], 'token', token)
end
for i = first, #KEYS do redis.call('SET', KEYS[i], token, 'EX', ARGV[5]) end
redis.call('EXPIRE', KEYS[1], snapshot_seconds)
return {'pending', token, redis.call('HGET', KEYS[1], 'bundle')}
"""

SAVE_ITEM_ACK = """
if redis.call('HGET', KEYS[1], 'token') ~= ARGV[1] then return false end
redis.call('HSETNX', KEYS[1], ARGV[2], ARGV[3])
return redis.call('HGET', KEYS[1], ARGV[2])
"""

MARKER_FUNCTION = """
local function mark_purchase(key, value, seconds)
    local previous = redis.call('GET', key)
    if previous then
        local ok, old = pcall(cjson.decode, previous)
        local incoming = cjson.decode(value)
        if ok and type(old) == 'table' and type(old.offset) == 'number' then
            -- A late receipt must not overwrite a newer purchase checkpoint.
            if old.partition ~= incoming.partition or old.offset > incoming.offset then
                redis.call('EXPIRE', key, seconds)
                return previous
            end
        end
    end
    redis.call('SET', key, value, 'EX', seconds)
    return value
end
"""

MARK_PURCHASE = MARKER_FUNCTION + "return mark_purchase(KEYS[1], ARGV[1], ARGV[2])"

FINISH = MARKER_FUNCTION + """
if redis.call('HGET', KEYS[1], 'token') ~= ARGV[1] then return false end
local done = redis.call('HGET', KEYS[1], 'completed')
if done then return done end
redis.call('HSET', KEYS[1], 'completed', ARGV[2])
redis.call('EXPIRE', KEYS[1], ARGV[3])
if ARGV[4] ~= '' then mark_purchase(KEYS[3], ARGV[4], ARGV[3]) end
if redis.call('GET', KEYS[2]) == ARGV[1] then redis.call('DEL', KEYS[2]) end
return ARGV[2]
"""


REJECT = """
if redis.call('HGET', KEYS[1], 'token') ~= ARGV[1] then return false end
if redis.call('HEXISTS', KEYS[1], 'completed') == 1 then return false end
redis.call('HSET', KEYS[1], 'rejected', ARGV[2])
redis.call('HDEL', KEYS[1], 'token')
redis.call('EXPIRE', KEYS[1], ARGV[3])
if redis.call('GET', KEYS[2]) == ARGV[1] then redis.call('DEL', KEYS[2]) end
return true
"""


class PurchaseError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def purchase_marker(raw_session_id, replay_run_id=None):
    scope = "live" if replay_run_id is None else f"replay:{replay_run_id}"
    return f"web:purchased:{scope}:{raw_session_id}"


def checkout_key(guest, raw_session_id, checkout_id):
    return f"web:purchase:{{{guest}}}:{raw_session_id}:{checkout_id}"


def valid_purchase(payload):
    if not isinstance(payload, dict) or payload.keys() != {
        "checkout_id", "raw_session_id", "mode", "cart_revision", "items",
    }:
        return False
    raw = payload["raw_session_id"]
    if (not valid_uuid4(payload["checkout_id"]) or not isinstance(raw, str)
            or not raw.startswith("web-") or not valid_uuid4(raw[4:])):
        return False
    items, revision, mode = payload["items"], payload["cart_revision"], payload["mode"]
    if not isinstance(items, list) or not 1 <= len(items) <= CART_PRODUCT_LIMIT or mode not in ("direct", "cart"):
        return False
    if mode == "direct" and (revision is not None or len(items) != 1):
        return False
    if mode == "cart" and (type(revision) is not int or revision < 0):
        return False
    products, events = set(), set()
    previous = None
    for item in items:
        if not isinstance(item, dict) or item.keys() != {"event_id", "sequence", "product_id", "quantity"}:
            return False
        quantity = item["quantity"]
        if type(quantity) is not int or quantity < 1 or (mode == "direct" and quantity != 1):
            return False
        if not valid_view(screen_event(item, raw)):
            return False
        if item["product_id"] in products or item["event_id"] in events:
            return False
        if previous is not None and item["sequence"] != previous + 1:
            return False
        previous = item["sequence"]
        events.add(item["event_id"])
        products.add(item["product_id"])
    return True


def screen_event(item, raw):
    return {"raw_session_id": raw, "event_id": item["event_id"],
            "sequence": item["sequence"], "product_id": item["product_id"]}


@contextmanager
def db_budget(deadline):
    remaining_seconds(deadline)
    with transaction.atomic():
        yield


def reserve(store, keys, signature, mode, bundle=""):
    _stage("redis_reserve")
    result = store.eval(
        RESERVE, len(keys), *keys, signature, bundle, uuid4().hex, mode, RETRY_SECONDS,
    )
    if result[0] == "rejected":
        rejected = json.loads(result[1])
        raise PurchaseError(rejected["error"], rejected["status"])
    if result[0] == "changed":
        raise PurchaseError("다른 구매에 사용한 구매 번호입니다.", 409)
    if result[0] == "reserved":
        raise PurchaseError("같은 장바구니 또는 행동을 사용한 구매가 처리 중입니다.", 409)
    return result


def reject_purchase(guest, items, store, group, active, token, error, status, deadline):
    def reject():
        with db_budget(deadline):
            # Serialize cancellation against the cart commit, not only other Redis writers.
            cart, _ = Cart.objects.select_for_update().get_or_create(pk=guest)
            if CartAction.objects.filter(
                cart=cart, action_type="purchase", event_id__in=[item["event_id"][4:] for item in items],
            ).exists():
                return
            store.eval(REJECT, 2, group, active, token,
                       json.dumps({"error": error, "status": status}), RETRY_SECONDS)
    run_db_retry(reject, deadline=deadline)


def prepare(payload, guest, user_id, clock, store, keys, signature, deadline, *, publish=True):
    _stage("cart_prepare")
    return run_db_retry(
        lambda: _prepare(payload, guest, user_id, clock, store, keys, signature, deadline, publish=publish),
        deadline=deadline,
    )


def _priced_items(payload, cards):
    items = [item for item in payload["items"]
             if ((cards.get(item["product_id"]) or {}).get("price") or 0) > 0]
    if not items:
        raise PurchaseError("결제할 수 있는 상품이 없습니다.", 422)
    payload["items"] = items
    return items


def _preflight(store, keys, signature, mode):
    if keys is None:
        return ["missing"]
    return reserve(store, keys, signature, mode)


def _prepare(payload, guest, user_id, clock, store, keys, signature, deadline, *, publish=True):
    items, mode = payload["items"], payload["mode"]
    ids = [item["product_id"] for item in items]
    with db_budget(deadline):
        if mode == "cart":
            cart = Cart.objects.select_for_update().filter(pk=guest).first()
        else:
            cart, _ = Cart.objects.select_for_update().get_or_create(pk=guest)
        actions = CartAction.objects.filter(cart=cart)
        event_ids = [item["event_id"][4:] for item in items]
        previous = list(actions.filter(event_id__in=event_ids).values_list(
            "event_id", "action_type", "product_id", "target_quantity",
        ))
        if previous:
            expected = {(event_id, "purchase", int(item["product_id"]), item["quantity"])
                        for event_id, item in zip(event_ids, items)}
            stored = {(str(event_id), kind, pid, count) for event_id, kind, pid, count in previous}
            if stored != expected:
                raise PurchaseError("이미 다른 장바구니 행동에 사용한 이벤트 ID입니다.", 409)
            # The committed actions prove completion, not the lost broker ACKs or receipt.
            return ["completed"]
        # Another request for this exact checkout may have finished while we waited.
        state = _preflight(store, keys, signature, mode)
        if state[0] not in ("missing", "recheck"):
            return state
        if cart is None or (mode == "cart" and cart.revision != payload["cart_revision"]):
            raise PurchaseError("장바구니가 변경되었습니다. 다시 확인해 주세요.", 409)
        lines = CartLine.objects.filter(cart=cart)
        if mode == "direct":
            lines = lines.filter(product_id=ids[0])
        rows = {str(pid): (pk, count) for pid, pk, count in lines.values_list("product_id", "pk", "quantity")}
        if mode == "cart" and ({pid: row[1] for pid, row in rows.items()}
                               != {item["product_id"]: item["quantity"] for item in items}):
            raise PurchaseError("현재 장바구니의 상품과 수량을 모두 확인해 주세요.", 409)

        if state[0] == "recheck":
            # The old lock expired. Only reacquire it under the original DB
            # revision/quantity checks, never reprice or re-date this checkout.
            return reserve(store, keys, signature, mode, state[1])

        cards = cards_for_product_ids(clock.at, ids)
        cursor = actions.order_by("-pk").values_list("pk", flat=True).first() or 0
        context = (user_id, clock, cards, rows, publish)
        if keys is None:
            _priced_items(payload, cards)
            return json.loads(_freeze(payload, cursor, context))
        bundle = _freeze(payload, cursor, context)
        remaining_seconds(deadline)
        return reserve(store, keys, signature, mode, bundle)


def _freeze(payload, cursor, context):
    user_id, clock, cards, rows, publish = context
    items = payload["items"]
    frozen = []
    for item in items:
        pid = item["product_id"]
        card = cards.get(pid)
        if not card or not card["historical"]:
            raise PurchaseError("해당 시점의 구매 가능한 상품이 없습니다.", 404)
        if not card["category_id"] or card["source_price"] is None:
            raise PurchaseError("구매 기록에 필요한 상품 정보가 없습니다.", 422)
        wire = None
        if publish:
            event = screen_event(item, payload["raw_session_id"])
            wire = json.dumps(behavior_message(user_id, event, clock, card, "purchase"),
                              ensure_ascii=False, allow_nan=False)
        pk, count = rows.get(pid, (None, 0))
        frozen.append({"card": card, "line_id": pk, "start_quantity": count,
                       "quantity": item["quantity"], "wire": wire})
    return json.dumps({"cursor": cursor, "items": frozen, "order": coupon_wallet.terms(payload, clock)}, cls=DjangoJSONEncoder,
                        ensure_ascii=False, allow_nan=False)


def apply_purchase(guest, items, bundle, store, group, token, deadline):
    return run_db_retry(
        lambda: _apply_purchase(guest, items, bundle, store, group, token, deadline),
        deadline=deadline,
    )


def _apply_purchase(guest, items, bundle, store, group, token, deadline):
    _stage("cart_commit")
    with db_budget(deadline):
        # A direct checkout reservation can survive a rolled-back first cart
        # INSERT in Redis. Recreate that empty cart before applying the purchase.
        cart, _ = Cart.objects.select_for_update().get_or_create(pk=guest)
        if store.hget(group, "token") != token:
            raise ScreenUnavailable
        actions = CartAction.objects.filter(cart=cart)
        ids = [item["event_id"][4:] for item in items]
        previous = list(actions.filter(event_id__in=ids).values_list(
            "event_id", "action_type", "product_id", "target_quantity",
        ))
        if previous:
            expected = {(event_id, "purchase", int(item["product_id"]), item["quantity"])
                        for event_id, item in zip(ids, items)}
            stored = {(str(event_id), kind, pid, count) for event_id, kind, pid, count in previous}
            if stored != expected:
                raise PurchaseError("이미 다른 장바구니 행동에 사용한 이벤트 ID입니다.", 409)
            return coupon_wallet.settle(guest, bundle, retry=True)

        # New rows, later additions and intervening reductions belong to the live cart.
        # Only units which still remain from the captured row may be subtracted.
        product_ids = [int(item["product_id"]) for item in items]
        decreases = dict(actions.filter(pk__gt=bundle["cursor"], product_id__in=product_ids, quantity_delta__lt=0)
                         .values("product_id").annotate(total=Sum("quantity_delta")).values_list("product_id", "total"))
        lines = {line.pk: line for line in CartLine.objects.filter(cart=cart, product_id__in=product_ids)}
        remove, update, changes = [], [], []
        eligible = timezone.now()
        for item, snapshot in zip(items, bundle["items"]):
            pid = int(item["product_id"])
            line = lines.get(snapshot["line_id"])
            count = 0
            if line is not None:
                original = max(0, snapshot["start_quantity"] + decreases.get(pid, 0))
                count = min(original, line.quantity, item["quantity"])
                if count:
                    line.quantity -= count
                    if line.quantity:
                        update.append(line)
                    else:
                        remove.append(line.pk)
            changes.append(CartAction(cart=cart, event_id=item["event_id"][4:], action_type="purchase",
                                      product_id=pid, quantity_delta=-count, target_quantity=item["quantity"],
                                      delivery_status="pending", eligible_at=eligible))
        if remove:
            CartLine.objects.filter(cart=cart, pk__in=remove).delete()
        if update:
            CartLine.objects.bulk_update(update, ["quantity"])
        CartAction.objects.bulk_create(changes)
        cart.revision += len(changes)
        cart.save(update_fields=["revision", "updated_at"])
        return coupon_wallet.settle(guest, bundle)


def response_for(receipt):
    if receipt.get("code") == "purchase_completed":
        return JsonResponse(receipt)
    return JsonResponse({field: receipt[field] for field in ("checkout_id", "receipts", "complete_url")})


def purchase_unavailable(payload, acknowledged=None):
    """A broker ACK count is progress, not a committed order or cart mutation."""
    total = len(payload["items"])
    partial = acknowledged is not None and 0 < acknowledged < total
    response = JsonResponse({
        "error": "구매 전송을 확인하지 못했습니다. 같은 구매 번호로 다시 시도해 주세요.",
        "code": "purchase_partial" if partial else "purchase_unknown",
        "checkout_id": payload["checkout_id"], "acknowledged": acknowledged, "total": total,
    }, status=503)
    response["Retry-After"] = "1"
    return response


# Preserve the existing single-item path for small carts. Bound both the
# amount of work in one Redis operation and unconfirmed Kafka sends.
BATCH_SIZE = 32
BATCH_MIN_ITEMS = 8

# The checkout and event keys are co-located on the existing Redis primary.
# Check every owner first. A busy item must not leave leases on other items.
CLAIM_BATCH = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
if redis.call('HGET', KEYS[1], 'token') ~= ARGV[1] then return {'busy'} end
local result = {'ok'}
for i = 2, #KEYS do
    local wire = redis.call('HGET', KEYS[i], 'wire')
    if wire and wire ~= ARGV[i+3] then return {'changed'} end
    local expires = tonumber(redis.call('HGET', KEYS[i], 'lease_until') or '0')
    if expires > now and redis.call('HGET', KEYS[i], 'owner') ~= ARGV[2] then return {'busy'} end
    result[i] = redis.call('HGET', KEYS[i], 'ack') or ''
end
for i = 2, #KEYS do
    if result[i] == '' then
        redis.call('HSET', KEYS[i], 'wire', ARGV[i+3], 'owner', ARGV[2], 'lease_until', now + ARGV[3])
        redis.call('EXPIRE', KEYS[i], ARGV[4])
    end
end
return result
"""

# Both copies of an ACK become visible together. Retry with the same owner
# and receipt is safe even when the Redis response itself was lost.
SAVE_PREFIX = """
local t = redis.call('TIME')
local now = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000)
if redis.call('HGET', KEYS[1], 'token') ~= ARGV[1] then return false end
for i = 2, #KEYS do
    local known = redis.call('HGET', KEYS[i], 'ack')
    local saved = redis.call('HGET', KEYS[1], ARGV[i*2])
    local ack = ARGV[i*2+1]
    if (saved and saved ~= ack) or (known and known ~= ack) then return false end
    if not known and (redis.call('HGET', KEYS[i], 'owner') ~= ARGV[2]
        or tonumber(redis.call('HGET', KEYS[i], 'lease_until') or '0') <= now) then return false end
end
for i = 2, #KEYS do
    redis.call('HSET', KEYS[1], ARGV[i*2], ARGV[i*2+1])
    redis.call('HSET', KEYS[i], 'ack', ARGV[i*2+1])
    redis.call('HDEL', KEYS[i], 'owner', 'lease_until')
    redis.call('EXPIRE', KEYS[i], ARGV[3])
end
return true
"""


def _receipt_items(bundle):
    receipt_items = []
    for snapshot in bundle["items"]:
        card = snapshot["card"]
        receipt_items.append({"product_id": card["id"], "quantity": snapshot["quantity"],
                              "brand": card["brand"], "brand_display": card["brand_display"],
                              "label": card.get("label"), "category": card.get("category"),
                              "category_code": card.get("category_code"),
                              "category_id": card.get("category_id"),
                              "category_display": card.get("category_display"),
                              "category_icon": card.get("category_icon"),
                              "price": card["price"], "price_unit": card["price_unit"]})
    return receipt_items


def _send_batch(wires, acks, raw, topic, deadline):
    from .screen_events import behavior_producer
    _stage("kafka_connect")
    producer = behavior_producer()
    deliveries = []
    send_error = None
    _stage("kafka_send")
    try:
        for wire, ack in zip(wires, acks):
            remaining_seconds(deadline)
            deliveries.append(None if ack else producer.send(topic, key=raw.encode(), value=wire.encode()))
    except (KafkaError, ScreenUnavailable) as exc:
        send_error = exc
        # Recover any acknowledged prefix even if enqueueing a later item failed.
        if not deliveries:
            raise
    return deliveries, send_error


def _finish(store, args, deadline):
    _stage("redis_finish")
    done = purchase_eval(store, FINISH, args, deadline)
    if not done:
        raise ScreenUnavailable
    return response_for(json.loads(done))


def _publish_batches(store, group, token, payload, bundle, saved_acks, clock, topic, deadline):
    from .screen_events import PUBLISH_LEASE_MS

    raw = payload["raw_session_id"]
    indices = [i for i, ack in enumerate(saved_acks) if ack is None]
    for start in range(0, len(indices), BATCH_SIZE):
        remaining_seconds(deadline)
        slots = indices[start:start + BATCH_SIZE]
        owner = uuid4().hex
        wires = [bundle["items"][i]["wire"] for i in slots]
        events = [json.loads(wire) for wire in wires]
        keys = [f"web:view:{raw}:{event['event_id']}" for event in events]
        if any(event["replay_run_id"] != clock.run_id for event in events):
            raise PurchaseError("행동을 기록할 재생 실행이 변경되었습니다.", 409)
        args = (len(keys) + 1, group, *keys, token, owner, PUBLISH_LEASE_MS, RETRY_SECONDS, *wires)
        _stage("redis_claim")
        status, *acks = purchase_eval(store, CLAIM_BATCH, args, deadline)
        if status == "changed":
            raise PurchaseError("다른 행동에 사용한 이벤트 ID입니다.", 409)
        if status != "ok" or len(acks) != len(slots):
            raise ScreenUnavailable

        # One producer, one Kafka key, ordered sends. Save only a contiguous
        # prefix so a missing earlier ACK cannot be hidden by a later success.
        deliveries, send_error = _send_batch(wires, acks, raw, topic, deadline)
        confirmed = []
        _stage("kafka_ack")
        try:
            for event, ack, delivery in zip(events, acks, deliveries):
                if not ack:
                    record = delivery.get(timeout=remaining_seconds(deadline))
                    ack = json.dumps({
                        "event_id": event["event_id"], "sequence": event["sequence"],
                        "replay_run_id": event["replay_run_id"], "topic": record.topic,
                        "partition": record.partition, "offset": record.offset,
                    })
                confirmed.append(ack)
        finally:
            if confirmed:
                pairs = [value for i, ack in zip(slots, confirmed) for value in (f"ack:{i}", ack)]
                args = (len(confirmed) + 1, group, *keys[:len(confirmed)], token, owner, RETRY_SECONDS, *pairs)
                _stage("redis_ack")
                if not purchase_eval(store, SAVE_PREFIX, args, deadline):
                    raise ScreenUnavailable
                _stage("kafka_ack")
                for i, ack in zip(slots, confirmed):
                    saved_acks[i] = ack
        if send_error is not None:
            _stage("kafka_send")
            raise send_error
        if len(confirmed) != len(slots):
            raise ScreenUnavailable


def _checkout_signature(payload):
    # Login may change on retry. Keep the original coupon owner in the reserved bundle.
    checkout = payload.copy()
    checkout.pop("_owner", None)
    return sha256(json.dumps(checkout, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def initial_state(store, keys, signature, payload):
    bundle = payload.get("_approved_bundle", "")
    if bundle and not store.exists(keys[0]):
        from .models import CheckoutAmount
        if CheckoutAmount.objects.filter(checkout_id=payload["checkout_id"]).exists():
            return ["completed"]
    return reserve(store, keys, signature, payload["mode"], bundle)


def publish_purchase(payload, user_id, guest, clock, topic, store, deadline):
    checkout_id, raw, items = payload["checkout_id"], payload["raw_session_id"], payload["items"]
    group = checkout_key(guest, raw, checkout_id)
    prefix = f"web:purchase:{{{guest}}}"
    keys = [group, f"{prefix}:active", *(f"{prefix}:event:{item['event_id']}" for item in items)]
    signature = _checkout_signature(payload)
    acknowledged = None
    token = None
    try:
        remaining_seconds(deadline)
        state = initial_state(store, keys, signature, payload)
        if state[0] in ("missing", "recheck"):
            state = prepare(payload, guest, user_id, clock, store, keys, signature, deadline,
                            publish=topic is not None)
        if state[0] == "completed":
            return JsonResponse({"code": "purchase_completed", "checkout_id": checkout_id,
                                 "message": "구매는 완료되었습니다."})
        if state[0] == "done":
            return response_for(json.loads(state[1]))
        _, token, encoded_bundle = state
        bundle = json.loads(encoded_bundle)
        # 발행 없이 예약했거나 기존 본문의 사용자 ID가 달라졌다면 재발행하지 않는다.
        first_wire = bundle["items"][0]["wire"]
        original = json.loads(first_wire) if first_wire else None
        if topic is None or original is None or original["user_id"] not in (None, user_id):
            apply_purchase(guest, items, bundle, store, group, token, deadline)
            receipt = {"code": "purchase_completed", "checkout_id": checkout_id,
                       "message": "구매는 완료되었습니다."}
            args = (3, group, keys[1], purchase_marker(raw, clock.run_id), token,
                    json.dumps(receipt), PURCHASE_SECONDS, "")
            return _finish(store, args, deadline)
        purchase_run_id = original["replay_run_id"]
        fields = [f"ack:{i}" for i in range(len(items))]
        receipts = []
        _stage("redis_read")
        saved_acks = store.hmget(group, fields)
        try:
            if len(items) >= BATCH_MIN_ITEMS:
                _publish_batches(store, group, token, payload, bundle, saved_acks, clock, topic, deadline)
        finally:
            acknowledged = sum(saved is not None for saved in saved_acks)
        for item, snapshot, field, saved in zip(items, bundle["items"], fields, saved_acks):
            if saved is None:
                remaining_seconds(deadline)
                response = publish_one(screen_event(item, raw), user_id, clock, topic, store, deadline,
                                       "purchase", proposed_wire=snapshot["wire"])
                if response.status_code != 200:
                    if response.status_code >= 500:
                        record_purchase_failure(ScreenUnavailable(), payload, acknowledged)
                        return purchase_unavailable(payload, acknowledged)
                    reject_purchase(guest, items, store, group, keys[1], token,
                                    json.loads(response.content)["error"], response.status_code, deadline)
                    return response
                acknowledged += 1
                _stage("redis_ack")
                saved = purchase_eval(store, SAVE_ITEM_ACK, (1, group, token, field, response.content.decode()), deadline)
                if not saved:
                    raise ScreenUnavailable
            receipts.append(json.loads(saved))

        receipt_items = _receipt_items(bundle)
        latest = max(receipts, key=lambda ack: ack["offset"])
        purchase_position = {"run_id": purchase_run_id, "partition": latest["partition"], "offset": latest["offset"]}
        receipt = {"checkout_id": checkout_id, "items": receipt_items, "receipts": receipts,
                   "complete_url": reverse("store-complete", args=[checkout_id]),
                   "replay_run_id": purchase_run_id, "reservation_token": token,
                   "purchase_position": purchase_position}
        # Keep other screens from consuming a coupon if the cart commits but receipt finalization fails.
        # An earlier completed purchase keeps its existing mark during this checkout.
        marker = purchase_marker(raw, purchase_run_id)
        position = json.dumps(purchase_position)
        _stage("redis_marker")
        purchase_eval(store, MARK_PURCHASE, (1, marker, position, PURCHASE_SECONDS), deadline)
        receipt.update(apply_purchase(guest, items, bundle, store, group, token, deadline) or {})
        # Finalize the Redis receipt only after the cart commit.
        # FINISH returns the existing receipt if only its Redis reply was lost.
        args = (3, group, keys[1], marker, token, json.dumps(receipt, ensure_ascii=False),
                PURCHASE_SECONDS, position)
        return _finish(store, args, deadline)
    except PurchaseError as exc:
        if token is not None:
            try:
                reject_purchase(guest, items, store, group, keys[1], token, str(exc), exc.status, deadline)
            except (ScreenUnavailable, RedisError, DatabaseError, InterfaceError) as error:
                record_purchase_failure(error, payload, acknowledged)
                return purchase_unavailable(payload, acknowledged)
        return api_error(str(exc), exc.status)
    except (ScreenUnavailable, RedisError, KafkaError, DatabaseError, InterfaceError) as exc:
        if isinstance(exc, (DatabaseError, InterfaceError)) and not cart_db_unavailable(exc):
            raise
        record_purchase_failure(exc, payload, acknowledged)
        return purchase_unavailable(payload, acknowledged)


def load_receipt(guest, raw_session_id, checkout_id):
    if (guest is None or not isinstance(raw_session_id, str) or not raw_session_id.startswith("web-")
            or not valid_uuid4(raw_session_id[4:]) or not valid_uuid4(str(checkout_id))):
        return None
    try:
        value = redis_client().hget(checkout_key(guest, raw_session_id, checkout_id), "completed")
    except RedisError:
        value = None
    if value:
        receipt = json.loads(value)
        return receipt if "items" in receipt else None

    return None
