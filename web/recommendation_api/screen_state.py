"""Read a screen's Kafka checkpoint and consume its pending coupon in the API database role."""
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from psycopg import Error as DatabaseError
from psycopg_pool import PoolTimeout
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from redis.exceptions import RedisError

from feature_store import feature_clients
from online_features import (
    OnlineFeatureReadError, RedisNotReadyError, check_redis_recovery_ready,
    is_action_applied, read_current_session,
)
from pg_retry import database_connection, request_deadline, retry_database


@asynccontextmanager
async def screen_stores(app):
    if getattr(app.state, "online_stores", None):
        yield
    else:
        # Polling and coupon checks also work before a recommendation bundle is configured.
        async with feature_clients() as stores:
            app.state.screen_stores = stores
            try:
                yield
            finally:
                del app.state.screen_stores


router = APIRouter(prefix="/internal/screen", lifespan=screen_stores)


class ScreenPosition(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run_id: str | None = Field(max_length=255)
    partition: int = Field(ge=0, lt=2**31, strict=True)
    offset: int = Field(ge=0, lt=2**63, strict=True)


class ScreenQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    raw_session_id: str = Field(pattern=r"^web-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
    pending: bool = Field(strict=True)
    last_action_position: ScreenPosition | None
    last_purchase_position: ScreenPosition | None = None
    replay_status: Literal["no_replay", "replaying", "operator_paused"]
    replay_run_id: str | None = Field(max_length=255)
    replay_at: AwareDatetime


class CouponQuery(ScreenQuery):
    expected_session_id: str = Field(min_length=1, max_length=255)
    expected_writer_run_id: str = Field(min_length=1, max_length=255)


def _result(status, session=None, writer=None, coupon=False):
    return {"status": status, "session_id": session, "writer_run_id": writer, "can_check_coupon": coupon}


async def _state(request, query, *, include_identity=False):
    deadline = request_deadline(request, getattr(request.app.state, 'request_timeout', 4.5))
    try:
        async with asyncio.timeout_at(deadline):
            return await _read_state(request, query, include_identity=include_identity)
    except TimeoutError:
        request.state.failure_error = "TimeoutError"
        return _result('unavailable')


async def _read_state(request, query, *, include_identity=False):
    live = query.replay_status == "no_replay"
    if (live and query.replay_run_id is not None) or (not live and not query.replay_run_id):
        return _result("unavailable")
    stores = getattr(request.app.state, "online_stores", None) or getattr(request.app.state, "screen_stores", {})
    store = stores.get(1 if live else 0)
    if store is None:
        return _result("unavailable")
    try:
        identity = await check_redis_recovery_ready(store, replay_run_id=query.replay_run_id)
        ack = query.last_action_position
        if ack is None and not query.pending:
            return _result("no_session")
        if ack is not None and ack.run_id != query.replay_run_id:
            return _result("pending")
        purchase = query.last_purchase_position
        if purchase is not None and purchase.run_id != query.replay_run_id:
            return _result("unavailable")
        current = await read_current_session(store, query.raw_session_id, replay_run_id=query.replay_run_id)
        if not current:
            # Without a processed position, an expired session and a delayed
            # unprocessed action are indistinguishable. Receipt TTL is not proof.
            return {**_result("pending"), "reason": "session_missing"}
        if not current["processed_position"]:
            return _result("pending")
        pos = current["processed_position"]
        writer, part, offset = pos["run_id"], pos["partition"], pos["offset"]
        if not writer or not 0 <= part < 2**31 or not 0 <= offset < 2**63:
            return _result("unavailable")
        if (not live and writer != query.replay_run_id) or (ack is not None and part != ack.partition):
            return _result("pending")
        # The live Kafka ACK carries null. DB 1 contains the live writer's own run ID.
        target = {**ack.model_dump(), "run_id": writer} if ack else None
        applied = is_action_applied(pos, target, pending=query.pending)
        if purchase is not None:
            purchase_target = {**purchase.model_dump(), "run_id": writer}
            applied = applied and is_action_applied(pos, purchase_target, pending=False)
        sid = current["session_id"]
        if not sid:
            return _result("no_session" if applied else "pending")
        age = query.replay_at - datetime.fromisoformat(current["last_accepted_at"])
        if age < timedelta(0):
            return _result("unavailable")
        if age > timedelta(minutes=30):
            return _result("no_session" if applied else "pending")
        if not applied:
            return _result("pending", sid, writer)
        can_check = False
        # The DE reader decodes a missing purchased flag as false. Only an explicit 0
        # at the same session/position can authorize the SQL operation.
        if not current["purchased"]:
            values = await store.hmget(f"rec:feat:current_session:{query.raw_session_id}",
                                       "session_id", "processed_position", "purchased")
            can_check = values == [sid, f"{writer}:{part}:{offset}", "0"]
        if await check_redis_recovery_ready(store, replay_run_id=query.replay_run_id) != identity:
            raise RedisNotReadyError('Redis restarted during the screen read')
        result = _result("applied", sid, writer, can_check)
        if include_identity:
            result['redis_run_id'] = identity
        return result
    except (OnlineFeatureReadError, RedisError, OSError, KeyError, ValueError, TypeError, OverflowError) as exc:
        request.state.failure_error = type(exc).__name__
        return _result("unavailable")


@router.post("/reflection")
async def screen_reflection(request: Request, query: ScreenQuery):
    return {**await _state(request, query), "request_id": request.state.request_id}


@router.post("/coupon")
async def screen_coupon(request: Request, query: CouponQuery):
    deadline = request_deadline(request, getattr(request.app.state, "request_timeout", 4.5))

    async def claim_once():
        # Recheck purchase/session state after waiting for a new primary.
        return await _claim_coupon(request, query)

    try:
        return await retry_database(claim_once, deadline=deadline)
    except (DatabaseError, PoolTimeout, TimeoutError, OSError) as exc:
        request.state.failure_error = type(exc).__name__
        request.state.failure_stage = "coupon_database"
        raise HTTPException(503, "Coupon database unavailable") from exc


async def _ensure_coupon_connected(request):
    check = getattr(request, "is_disconnected", None)
    if check is not None and await check():
        raise HTTPException(499, "Coupon client disconnected")


async def _claim_coupon(request, query):
    await _ensure_coupon_connected(request)
    result = {"request_id": request.state.request_id, "prediction_id": None}
    row = await _state(request, query, include_identity=True)
    if row['status'] == 'unavailable':
        request.state.result_reason = 'state_unavailable'
        return {**result, 'status': 'unavailable'}
    if (row["status"] != "applied" or not row["can_check_coupon"]
            or row["session_id"] != query.expected_session_id or row["writer_run_id"] != query.expected_writer_run_id):
        return result
    pool = getattr(request.app.state, "conversion_pool", None)
    if pool is None:
        request.state.result_reason = "pool_unavailable"
        raise HTTPException(503, "Coupon database unavailable")
    identity = row.get('redis_run_id')
    if not isinstance(identity, str) or not identity:
        request.state.result_reason = "identity_unavailable"
        return {**result, 'status': 'unavailable'}

    async def recheck():
        current = await _state(request, query, include_identity=True)
        if (current['status'] != 'applied' or not current['can_check_coupon']
                or current['session_id'] != query.expected_session_id
                or current['writer_run_id'] != query.expected_writer_run_id
                or current.get('redis_run_id') != identity):
            raise RedisNotReadyError('Coupon authorization changed while waiting for the database')

    try:
        async with database_connection(pool) as db:
            # The production pool uses autocommit: the final check must precede a real commit.
            async with db.transaction():
                await recheck()
                cursor = await db.execute(
                    """UPDATE conversion.prediction
                          SET coupon_shown = TRUE, coupon_shown_at = clock_timestamp()
                        WHERE source = 'web' AND replay_run_id IS NOT DISTINCT FROM %s AND session_id = %s
                          AND (raw_session_id IS NULL OR raw_session_id = %s) AND occurred_at <= %s
                          AND coupon_claimed_at IS NOT NULL AND coupon_shown IS NULL
                        RETURNING prediction_id""",
                    (query.replay_run_id, row["session_id"], query.raw_session_id, query.replay_at),
                )
                claim = await cursor.fetchone()
                await recheck()
                await _ensure_coupon_connected(request)
                # Redis and PostgreSQL have no shared transaction; this is the final pre-commit fence.
    except RedisNotReadyError:
        request.state.result_reason = "recheck_failed"
        return {**result, 'status': 'unavailable'}
    if claim:
        result["prediction_id"] = claim[0]
    return result
