"""Read a screen's Kafka checkpoint and consume its pending coupon in the API database role."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from psycopg import Error as DatabaseError
from psycopg_pool import PoolTimeout
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field
from redis.exceptions import RedisError

from feature_store import feature_clients
from online_features import OnlineFeatureReadError, is_action_applied, read_current_session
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
    replay_status: Literal["no_replay", "replaying", "operator_paused"]
    replay_run_id: str | None = Field(max_length=255)
    replay_at: AwareDatetime


class CouponQuery(ScreenQuery):
    expected_session_id: str = Field(min_length=1, max_length=255)
    expected_writer_run_id: str = Field(min_length=1, max_length=255)


def _result(status, session=None, writer=None, coupon=False):
    return {"status": status, "session_id": session, "writer_run_id": writer, "can_check_coupon": coupon}


async def _state(request, query):
    live = query.replay_status == "no_replay"
    if (live and query.replay_run_id is not None) or (not live and not query.replay_run_id):
        return _result("unavailable")
    stores = getattr(request.app.state, "online_stores", None) or getattr(request.app.state, "screen_stores", {})
    store = stores.get(1 if live else 0)
    if store is None:
        return _result("unavailable")
    ack = query.last_action_position
    if ack is None and not query.pending:
        return _result("no_session")
    if ack is not None and ack.run_id != query.replay_run_id:
        return _result("pending")
    try:
        current = await read_current_session(store, query.raw_session_id, replay_run_id=query.replay_run_id)
        if not current or not current["processed_position"]:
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
        if current["purchased"]:
            return _result("applied", sid, writer)
        # The DE reader decodes a missing purchased flag as false. Only an explicit 0
        # at the same session/position can authorize the SQL operation.
        values = await store.hmget(f"rec:feat:current_session:{query.raw_session_id}",
                                   "session_id", "processed_position", "purchased")
        can_check = values == [sid, f"{writer}:{part}:{offset}", "0"]
        return _result("applied", sid, writer, can_check)
    except (OnlineFeatureReadError, RedisError, OSError, KeyError, ValueError, TypeError, OverflowError):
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
        raise HTTPException(503, "Coupon database unavailable") from exc


async def _claim_coupon(request, query):
    result = {"request_id": request.state.request_id, "prediction_id": None}
    row = await _state(request, query)
    if (row["status"] != "applied" or not row["can_check_coupon"]
            or row["session_id"] != query.expected_session_id or row["writer_run_id"] != query.expected_writer_run_id):
        return result
    pool = getattr(request.app.state, "conversion_pool", None)
    if pool is None:
        raise HTTPException(503, "Coupon database unavailable")
    async with database_connection(pool) as db:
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
    if claim:
        result["prediction_id"] = claim[0]
    return result
