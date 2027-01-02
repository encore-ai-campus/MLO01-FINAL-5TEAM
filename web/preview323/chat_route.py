"""Authenticated live chat. Bind the same bundle for history and scoring."""
import asyncio
import logging
import time
import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field


router = APIRouter()
logger = logging.getLogger("uvicorn.error")


class Position(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    run_id: None
    partition: int = Field(ge=0, lt=2**31)
    offset: int = Field(ge=0, lt=2**63)


class Turn(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    scope: str = Field(pattern=r"^[a-f0-9]{64}$")
    browser: str = Field(pattern=r"^web-[a-f0-9]{8}-[a-f0-9]{4}-4[a-f0-9]{3}-[89ab][a-f0-9]{3}-[a-f0-9]{12}$")
    user: str | None = Field(max_length=256)
    position: Position | None
    question: str = Field(max_length=350)
    reset: bool


def prepare():
    if not os.getenv("CHAT_DAILY_ROOT"):
        raise RuntimeError("Mount verified daily evidence and set CHAT_DAILY_ROOT")
    from resources323 import vectors
    vectors()
    from session323 import SessionStore
    from shopping import AUDIT
    if not os.access(AUDIT, os.W_OK):
        raise RuntimeError("CHAT_LOG_DIR must be writable")
    return SessionStore()


@router.post("/internal/chat")
async def chat(request: Request, turn: Turn):
    from resources323 import ACTIVE_RANKER
    from reason_route import request_id as trace_id
    from online_features import check_redis_recovery_ready
    if (turn.reset and turn.question) or (not turn.reset and not turn.question.strip()):
        raise HTTPException(422, "Invalid turn")
    state = request.app.state
    request_id = request.state.request_id
    try:
        # Leave time for state persistence and the Django/browser response.
        until = time.monotonic() + 4.1
        async with asyncio.timeout(4.6):
            client = state.online_stores[1]
            await check_redis_recovery_ready(client, replay_run_id=None)
            bundle = None if turn.reset else state.request_bundles.pin()
            token = ACTIVE_RANKER.set(None if turn.reset else bundle.assets.predictor)
            trace_token = trace_id.set(request_id)
            try:
                code, result = await state.chat_store.respond(
                    turn.model_dump(), client, state.relation_pool,
                    None if turn.reset else bundle.assets.policy,
                    None if turn.reset else bundle.version.retriever_version, clock=state.online_stores.get(0),
                    until=until,
                )
            finally:
                trace_id.reset(trace_token)
                ACTIVE_RANKER.reset(token)
        return JSONResponse({**result, "request_id": request_id}, status_code=code)
    except Exception as exc:
        logger.error("chat unavailable request_id=%s cause=%s", request_id, type(exc).__name__)
        return JSONResponse({"code": "chat_unavailable", "request_id": request_id}, status_code=503)
