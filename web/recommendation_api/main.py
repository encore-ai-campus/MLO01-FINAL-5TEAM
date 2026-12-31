import asyncio
from contextlib import asynccontextmanager
import json
import logging
import math
import os
from pathlib import Path
from secrets import compare_digest
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg import Error as DatabaseError
from psycopg_pool import PoolTimeout
from pydantic import AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field, PositiveInt, ValidationError
from redis.exceptions import RedisError, TimeoutError as RedisTimeoutError
from starlette.requests import ClientDisconnect

from detail_recommendations import recommend_detail
from home_exploration import load_product_windows, read_exploration_counts
from serving_metrics import measure_stage
from conversion_model import conversion_resources
from conversion_predictions import router as conversion_router
from online_features import (
    OnlineFeatureReadError, RedisNotReadyError, check_redis_recovery_ready, is_redis_timeout,
)
from relation_lookup import read_neighbors_async
from request_bundle import BundleUnavailable
from screen_state import router as screen_state_router
from serving_metrics import ServingMetrics
from serving_runtime import serving_lifespan
from serving_tasks import FallbackReason, FallbackRefresh, PersonalizationSkipped, RankExecutor


logger = logging.getLogger('uvicorn.error')
bearer = HTTPBearer(auto_error=False)
internal_token = Path('/run/secrets/recommendation_token').read_bytes().strip()
if not internal_token:
    raise RuntimeError('The recommendation service token is empty')


class ActionPosition(BaseModel):
    run_id: str | None
    partition: int = Field(ge=0, le=2**31 - 1, strict=True)
    offset: int = Field(ge=0, le=2**63 - 1, strict=True)


class RecommendationInput(BaseModel):
    model_config = ConfigDict(extra='allow')
    source: Literal['web', 'replay', 'loadtest'] = 'web'
    popular_only: bool = Field(default=False, strict=True)
    request_purpose: Literal['home_popular'] | None = None
    session_id: str | None = None
    raw_session_id: str | None = Field(default=None, min_length=1, max_length=256)
    user_id: str | None = Field(default=None, min_length=1, max_length=256)
    pending: bool | None = Field(default=None, strict=True)
    last_action_position: ActionPosition | None = None
    page: str | None = None
    category_key: str | None = None
    current_product_id: PositiveInt | None = None
    excluded_ids: list[PositiveInt] = Field(default_factory=list)
    limit: int = Field(default=10, ge=1, le=10)
    replay_status: str | None = None
    clock_failure_reason: Literal['redis_timeout'] | None = None
    replay_run_id: str | None = None
    replay_at: AwareDatetime | None = Field(
        default=None, validation_alias=AliasChoices('replay_at', 'replay_clock_at', 'replay_time_utc'),
    )


class DetailRecommendationInput(RecommendationInput):
    last_purchase_position: ActionPosition | None = None
    source: Literal['web'] = 'web'
    page: Literal['detail']
    current_product_id: int = Field(gt=0, lt=2**63, strict=True)
    raw_session_id: str = Field(pattern=r'^web-[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$')


_EXPECTED_FALLBACKS = {
    FallbackReason.SCREEN_REQUESTED_POPULAR, FallbackReason.NO_SESSION, FallbackReason.ACTION_PENDING,
    FallbackReason.ACTION_NOT_APPLIED, FallbackReason.DETAIL_NO_NEIGHBORS, FallbackReason.NO_RECOMMENDATIONS,
    FallbackReason.EMPTY_SESSION_EVENTS, FallbackReason.SESSION_CHANGED,
}


def _log_failure(path, state, status, elapsed):
    cause = state.get("result_reason")
    if path == "/internal/screen/coupon":
        if status < 500 and not cause:
            return
        kind = "coupon"
        stage = "coupon_database" if status >= 500 else "coupon_state"
    elif path in ("/internal/recommendations", "/internal/recommendations/detail"):
        if status < 500 and (not state.get("is_fallback") or cause in _EXPECTED_FALLBACKS):
            return
        kind = "recommendation"
        stage = {
            "overloaded": "admission", "bundle_unavailable": "bundle",
            "clock_unavailable": "clock", "redis_timeout": "session",
            "redis_not_ready": "session", "feature_store_unavailable": "session",
            "rank_budget": "ranking", "ranking_unavailable": "ranking",
        }.get(cause, "detail" if path.endswith("/detail") else "recommend")
    else:
        return
    stage = "send" if cause == "send_timeout" else state.get("failure_stage", stage)
    logger.warning(
        "operation_failed status=%s kind=%s stage=%s reason=%s error=%s request_id=%s "
        "elapsed_ms=%d service=recommendation_api",
        status, kind, stage, cause or "unavailable", state.get("failure_error", "-"),
        state["request_id"], round(elapsed * 1000),
    )


def _log_result(scope, status, state, elapsed_seconds):
    ident = state['request_id']
    if scope['path'] == '/internal/conversion-predictions':
        elapsed = elapsed_seconds * 1000
        logger.info('conversion request_id=%s status=%s elapsed_ms=%.3f', ident, status, elapsed)
    elif scope['path'] != '/metrics':
        logger.info('recommendation request_id=%s status=%s result=%s reason=%s', ident, status,
                    state.get('ranking_mode', 'none'), state.get('result_reason', 'none'))


class RequestTiming:
    def __init__(self, app, metrics=None):
        self.app = app
        self.metrics = metrics

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http':
            return await self.app(scope, receive, send)
        state = scope.setdefault('state', {})
        state['started_at'] = asyncio.get_running_loop().time()
        value = dict(scope['headers']).get(b'x-request-id')
        try:
            ident = UUID(value.decode('ascii')) if value else uuid4()
        except (UnicodeError, ValueError):
            ident = uuid4()
            state['bad_request_id'] = True
        state['request_id'] = str(ident)
        status = 500

        async def actual_send(message):
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
                headers = list(message.get('headers', ()))
                headers.append((b'x-request-id', state['request_id'].encode('ascii')))
                message = {**message, 'headers': headers}
            deadline = state.get('recommendation_deadline')
            if deadline is None:
                return await send(message)
            # A stalled client must not hold a permit indefinitely. An immediately
            # writable deadline fallback can still be sent without suspending.
            try:
                async with asyncio.timeout_at(deadline):
                    await send(message)
            except TimeoutError:
                status = 504
                state['result_reason'] = 'send_timeout'
                raise
        try:
            await self.app(scope, receive, actual_send)
        except Exception as exc:
            state["failure_error"] = type(exc).__name__
            raise
        finally:
            elapsed_seconds = asyncio.get_running_loop().time() - state['started_at']
            _log_failure(scope['path'], state, status, elapsed_seconds)
            if self.metrics is not None:
                self.metrics.observe_request(scope['path'], status, elapsed_seconds, state)
            _log_result(scope, status, state, elapsed_seconds)


async def authenticate(
    request: Request,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
):
    if credentials is None or not compare_digest(credentials.credentials.encode(), internal_token):
        raise HTTPException(
            401, 'Internal service authentication required', headers={'WWW-Authenticate': 'Bearer'},
        )
    if getattr(request.state, 'bad_request_id', False):
        raise HTTPException(422, 'Invalid X-Request-ID')


async def _disconnect(request):
    # Only this task reads receive after the request body has been fully consumed.
    while (await request.receive())['type'] != 'http.disconnect':
        pass


async def _while_connected(request, work):
    disconnected = asyncio.create_task(_disconnect(request))
    job = asyncio.create_task(work)
    try:
        done, _ = await asyncio.wait((disconnected, job), return_when=asyncio.FIRST_COMPLETED)
        if disconnected in done:
            disconnected.result()
            raise ClientDisconnect()
        return job.result()
    finally:
        for task in (job, disconnected):
            if not task.done():
                task.cancel()
        await asyncio.gather(job, disconnected, return_exceptions=True)


def _fallback_clock(payload, snapshot):
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    clock = payload if any(payload.get(k) for k in ('replay_status', 'replay_run_id', 'replay_at')) else snapshot
    status = clock.get('replay_status')
    if status == 'no_replay' and not clock.get('replay_run_id') and not snapshot.get('replay_run_id'):
        return None, None, 'live'
    run_id = clock.get('replay_run_id') or 'base'
    replay_at = (clock.get('replay_at') or clock.get('replay_time_utc')) if run_id != 'base' else None
    if snapshot.get('replay_run_id') and snapshot['replay_run_id'] != run_id:
        return 'base', None, 'unknown'
    if status in ('clock_unavailable', 'unavailable'):
        return run_id, replay_at, 'retained'
    if status not in (None, 'replaying', 'operator_paused', 'waiting_daily_batch'):
        return 'base', None, 'unknown'
    return run_id, replay_at, 'replay' if replay_at is not None else 'unknown'


def _fallback_input(payload, snapshot=None):
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    run_id, replay_at, _ = _fallback_clock(payload, snapshot)
    excluded = snapshot.get('excluded_ids') or ()
    if isinstance(excluded, (int, str)):
        excluded = (excluded,)
    return dict(
        category_key=payload.get('category_key') or snapshot.get('category_key'),
        current_product_id=payload.get('current_product_id') or snapshot.get('current_product_id'),
        excluded_ids=(*payload.get('excluded_ids', ()), *excluded),
        limit=payload.get('limit', 10), replay_run_id=run_id, replay_at=replay_at,
    )


def _observe_clock(state, payload, snapshot=None):
    if state.fallback_refresh.read_object is not None:
        run_id, replay_at, mode = _fallback_clock(payload, snapshot)
        state.fallback_refresh.observe(run_id, replay_at, mode)


def _fallback(request, reason):
    state = request.app.state
    payload = request.state.payload
    snapshot = getattr(request.state, 'session_snapshot', None)
    context = _fallback_input(payload, snapshot)
    result = {
        **state.fallback.recommend(request.state.request_id, **context),
        'fallback_reason': reason,
        'feature_read_at': None,
        'interest_day_revisions': None,
        'interest7d_as_of_at': None,
    }
    if payload.get('source') == 'replay':
        if isinstance(snapshot, dict):
            sid = snapshot.get('session_id')
            if isinstance(sid, str):
                result['session_id'] = sid
            if 'feature_record' in snapshot:
                result['feature_record'] = snapshot['feature_record']
    if getattr(request.state, 'detail_request', False):
        # Never relax purchase exclusions or return popularity on a relation/store error.
        excluded = {str(pid) for pid in context['excluded_ids']}
        excluded.add(str(context['current_product_id']))
        items = result['items'] if reason == FallbackReason.DETAIL_NO_NEIGHBORS else []
        items = [row for row in items if str(row.get('product_id', row.get('item_id'))) not in excluded]
        result['items'] = [{**row, 'rank': index} for index, row in enumerate(items, 1)]
        result['recommendations'] = [str(row.get('product_id', row.get('item_id'))) for row in items]
        if reason != FallbackReason.DETAIL_NO_NEIGHBORS:
            result['status'] = 'unavailable'
    request.state.result_reason = reason
    request.state.fallback_reason = reason
    request.state.is_fallback = True
    request.state.ranking_mode = 'fallback'
    request.state.returned = len(result['recommendations'])
    counts = state.timeout_counts
    if reason in counts and reason != 'total':
        counts[reason] += 1
        counts['total'] += 1
    logger.info('recommendation_fallback request_id=%s fallback_reason=%s timeout_count=%d reason_count=%d',
                request.state.request_id, reason, counts['total'], counts.get(reason, 0))
    return result


async def _home_exploration(request, bundle, payload, snapshot, deadline):
    state = request.app.state
    snapshot.pop('home_product_windows', None)
    snapshot.pop('exploration_counts', None)
    if (os.getenv('REC_HOME_EXPLORATION_ENABLED') == '1' and snapshot['screen_related_only']
            and request.headers.get('X-Home-Exploration') == '1'
            and payload.get('page') == 'home' and payload.get('limit', 10) == 10
            and not payload.get('excluded_ids')):
        snapshot['exploration_counts'] = await read_exploration_counts(
            state, bundle, snapshot, deadline,
        )
        if snapshot['exploration_counts'] is not None:
            snapshot['home_product_windows'] = getattr(state, 'home_product_windows', ())


async def _personalized(request, bundle, payload, deadline, permit, *, read, interests, rank):
    state = request.app.state
    with measure_stage(request, 'session'):
        snapshot = await read(request, payload, bundle)
    snapshot['screen_related_only'] = bool(
        payload.get('source', 'web') == 'web' and payload.get('raw_session_id')
        and payload.get('page') in ('home', 'list')
    )
    request.state.session_snapshot = snapshot
    _observe_clock(state, payload, snapshot)
    ids = interests(snapshot)
    with measure_stage(request, 'relations'):
        rows = await read_neighbors_async(state.relation_pool, bundle, ids, request.state.request_id)
    enrich = getattr(state, 'read_candidate_inputs', None)
    if enrich is not None:
        with measure_stage(request, 'candidate_inputs'):
            await enrich(request, bundle, snapshot, rows)
    await _home_exploration(request, bundle, payload, snapshot, deadline)
    with measure_stage(request, 'ranking'):
        ranked = await state.rank_executor.run(request, deadline, rank, bundle, snapshot, rows, admission=permit)
    if isinstance(snapshot, dict) and snapshot.get('redis_run_id'):
        # SQL and ranking may outlive a Redis restart. Revalidate before publishing personalization.
        run = snapshot['replay_run_id']
        try:
            identity = await check_redis_recovery_ready(
                state.online_stores[0 if run is not None else 1], replay_run_id=run,
            )
            if identity != snapshot['redis_run_id']:
                raise RedisNotReadyError('Redis restarted during recommendation')
        except RedisNotReadyError as exc:
            raise PersonalizationSkipped(FallbackReason.REDIS_NOT_READY) from exc
        except OnlineFeatureReadError as exc:
            reason = FallbackReason.REDIS_TIMEOUT if is_redis_timeout(exc) else FallbackReason.FEATURE_STORE_UNAVAILABLE
            raise PersonalizationSkipped(reason) from exc
    if asyncio.get_running_loop().time() >= deadline:
        raise TimeoutError('Recommendation deadline elapsed')
    # Internal callers can also hide specific products independently of purchase history.
    if payload.get('excluded_ids'):
        hidden = {str(product) for product in payload['excluded_ids']}
        ranked = {**ranked, 'recommendations': [pid for pid in ranked['recommendations'] if str(pid) not in hidden]}
        if 'items' in ranked:
            visible = [item for item in ranked['items'] if str(item['item_id']) not in hidden]
            ranked['items'] = [{**item, 'rank': index} for index, item in enumerate(visible, 1)]
    if (not ranked.get('recommendations')
            and ranked.get('recommendation_basis') not in ('personalized', 'product_relations')):
        return _fallback(request, FallbackReason.NO_RECOMMENDATIONS)
    if 'limit' in payload:
        limit = payload['limit']
        ranked = {**ranked, 'recommendations': ranked['recommendations'][:limit]}
        if 'items' in ranked:
            ranked['items'] = ranked['items'][:limit]
    request.state.candidate_count = ranked.get('candidate_count')
    request.state.returned = len(ranked['recommendations'])
    request.state.ranking_mode = ranked['ranking_mode']
    if isinstance(snapshot, dict) and 'feature_record' in snapshot:
        record = {"request_id": request.state.request_id, **snapshot['feature_record']}
        logger.info("recommendation_features %s", json.dumps(record, separators=(",", ":")))
    request.state.is_fallback = False
    if payload.get('source') != 'replay' and payload.get('raw_session_id') and isinstance(snapshot, dict):
        position = snapshot.get('processed_position')
        sid = snapshot.get('session_id')
        if isinstance(sid, str) and isinstance(position, dict) and isinstance(position.get('run_id'), str):
            ranked = {**ranked, 'screen_session_id': sid, 'screen_writer_run_id': position['run_id']}
    elif payload.get('source') == 'replay' and isinstance(snapshot, dict):
        extras = {}
        sid = snapshot.get('session_id')
        if isinstance(sid, str):
            extras['session_id'] = sid
        if 'feature_record' in snapshot:
            extras['feature_record'] = snapshot['feature_record']
        if extras:
            ranked = {**ranked, **extras}
    if isinstance(snapshot, dict):
        ranked = {**ranked, 'recent_viewed_products': list(dict.fromkeys(
            str(pid) for pid in snapshot.get('recent_viewed_products', ())
        ))[:20]}
    return {**ranked, 'request_id': request.state.request_id, 'status': 'ok', 'is_fallback': False}


async def admit_recommendation(request: Request, _auth: Annotated[None, Depends(authenticate)]):
    slots = request.app.state.recommendation_slots
    # No suspension between checking and acquiring an available slot on this loop.
    if slots.locked():
        request.state.ranking_mode = 'rejected'
        request.state.result_reason = 'overloaded'
        raise HTTPException(503, 'Recommendation capacity exceeded', headers={'Retry-After': '1'})
    async with slots:
        request.state.recommendation_deadline = request.state.started_at + request.app.state.request_timeout
        # Let a burst compete for admission before synchronous popularity replies
        # can monopolize the loop. No backlog of tasks waiting for a free slot.
        await asyncio.sleep(0)
        yield


async def recommend(request: Request, _slot: Annotated[None, Depends(admit_recommendation, scope='request')]):
    result = await _recommend(request)
    if isinstance(result, Response) or request.state.payload.get('page') != 'home':
        return result
    # The recommendation is already a JSON-compatible tree apart from typed
    # values such as datetimes. Encode only those leaves with FastAPI.
    body = json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(',', ':'), default=jsonable_encoder)
    return Response(content=body, media_type='application/json')


def _validated_input(request, raw):
    try:
        payload = (
            (DetailRecommendationInput if request.state.detail_request else RecommendationInput)
            .model_validate_json(raw).model_dump(exclude_unset=True) if raw else {}
        )
    except ValidationError as exc:
        raise HTTPException(422, 'Invalid recommendation request') from exc
    request.state.payload = payload
    purpose = payload.get('request_purpose')
    if purpose is not None:
        if (request.state.detail_request or payload.get('page') != 'home'
                or payload.get('popular_only') is not True
                or payload.get('source', 'web') != 'web' or not payload.get('raw_session_id')):
            raise HTTPException(422, 'Invalid home popularity context')
        request.state.request_purpose = purpose
    return payload


async def _recommend(request):
    state = request.app.state
    request.state.payload = {}
    request.state.request_purpose = None
    request.state.detail_request = request.url.path == '/internal/recommendations/detail'
    deadline = request.state.recommendation_deadline
    budget = asyncio.timeout_at(deadline)
    try:
        async with budget:
            if asyncio.get_running_loop().time() >= deadline:
                raise TimeoutError
            raw = await request.body()
            payload = _validated_input(request, raw)
            # Retain validated purpose before any setup/clock/early fallback.
            # One in-memory model snapshot remains pinned for the whole request.
            registry = getattr(state, 'request_bundles', None)
            try:
                bundle = registry.pin() if registry is not None else None
            except BundleUnavailable:
                bundle = None
            request.state.recommendation_bundle = bundle
            _observe_clock(state, payload)
            if payload.get('clock_failure_reason') == 'redis_timeout':
                return _fallback(request, FallbackReason.REDIS_TIMEOUT)
            if request.state.detail_request:
                if not raw:
                    raise HTTPException(422, 'Detail product context required')
                if bundle is None:
                    return _fallback(request, FallbackReason.BUNDLE_UNAVAILABLE)
                async with state.rank_executor.detail_slot():
                    return await _while_connected(request, recommend_detail(
                        request, bundle, payload,
                    ))
            if payload.get('popular_only'):
                return _fallback(request, FallbackReason.SCREEN_REQUESTED_POPULAR)
            if bundle is None:
                return _fallback(request, FallbackReason.BUNDLE_UNAVAILABLE)
            read = getattr(state, 'read_session_inputs', None)
            interests = getattr(state, 'interest_item_ids', None)
            rank = getattr(state, 'rank_recommendations', None)
            if read is None or interests is None or rank is None:
                return _fallback(request, FallbackReason.PERSONALIZATION_UNAVAILABLE)
            with state.rank_executor.admission() as permit:
                work = _personalized(
                    request, bundle, payload, deadline, permit, read=read, interests=interests, rank=rank
                )
                return await _while_connected(request, work)
    except ClientDisconnect:
        request.state.result_reason = 'client_disconnected'
        return Response(status_code=499)
    except (KeyError, ValueError, TypeError, OverflowError) as exc:
        if not request.state.detail_request:
            raise
        return _fallback(request, FallbackReason.DETAIL_INPUTS_UNAVAILABLE)
    except OnlineFeatureReadError:
        if not request.state.detail_request:
            raise
        return _fallback(request, FallbackReason.FEATURE_STORE_UNAVAILABLE)
    except PersonalizationSkipped as exc:
        return _fallback(request, exc.reason)
    except RedisTimeoutError as exc:
        request.state.failure_error = type(exc).__name__
        return _fallback(request, FallbackReason.REDIS_TIMEOUT)
    except TimeoutError:
        request.state.failure_error = "TimeoutError"
        # The loop can fire the timer just before the nominal deadline on coarse clocks.
        expired = budget.expired() or asyncio.get_running_loop().time() >= deadline
        reason = FallbackReason.DEADLINE if expired else FallbackReason.DEPENDENCY_TIMEOUT
        return _fallback(request, reason)
    except (BundleUnavailable, RedisError, DatabaseError, PoolTimeout, ConnectionError, OSError) as exc:
        request.state.failure_error = type(exc).__name__
        return _fallback(request, type(exc).__name__)



async def model_version(name: str, request: Request, response: Response):
    """Report only the snapshot currently loaded by this serving process."""
    response.headers['Cache-Control'] = 'no-store'
    state = request.app.state
    if name == 'rec_model':
        registry = getattr(state, 'request_bundles', None)
        try:
            if registry is None:
                raise BundleUnavailable('No recommendation registry')
            version = registry.pin().version
        except BundleUnavailable as exc:
            raise HTTPException(503, 'Recommendation model is not loaded') from exc
        return {'rec_model_version': version.rec_model_version,
                'bundle_sha256': version.bundle_sha256}
    if name == 'conversion_model':
        loader = getattr(state, 'conversion_models', None)
        model = getattr(loader, 'current', None)
        if model is None:
            raise HTTPException(503, 'Conversion model is not loaded')
        # Legacy receipt/logistic files verify the model, not a published bundle.
        # Keep that distinction so deployment checks cannot falsely pass.
        return {'conversion_model_version': model.version,
                'model_sha256': model.scorer.artifact_sha256,
                'bundle_sha256': getattr(model, 'bundle_sha256', None)}
    raise HTTPException(404, 'Unknown model')


async def metrics_endpoint(request: Request):
    """Expose Prometheus text metrics for internal scraping."""
    body, content_type = request.app.state.serving_metrics.render()
    return Response(content=body, media_type=content_type)


def create_app(lifespan=serving_lifespan):
    metrics = ServingMetrics()

    @asynccontextmanager
    async def resources(app):
        from fallback_popularity import FallbackPopularity

        timeout = float(os.getenv('REC_REQUEST_TIMEOUT_S', '4.5'))
        slots = int(os.getenv('REC_RANK_CONCURRENCY', '4'))
        if not math.isfinite(timeout) or timeout <= 0 or slots < 1:
            raise ValueError('Invalid recommendation deadline or ranking concurrency')
        state = app.state
        workers = int(os.getenv('WEB_CONCURRENCY', '1'))
        pod_limit = int(os.getenv('REC_MAX_RECOMMENDATIONS_PER_POD', '64'))
        personalized = int(os.getenv('REC_MAX_PERSONALIZED_INFLIGHT', '5'))
        # Uvicorn starts WEB_CONCURRENCY independent processes in the API container.
        # Round down so their combined in-flight count never exceeds the pod budget.
        if workers < 1 or pod_limit // workers <= max(0, personalized):
            raise ValueError('REC_MAX_RECOMMENDATIONS_PER_POD must leave fallback capacity for each worker')
        state.recommendation_slots = asyncio.BoundedSemaphore(pod_limit // workers)
        state.fallback = FallbackPopularity.from_image()
        state.request_timeout = timeout
        state.timeout_counts = dict.fromkeys(
            (
                FallbackReason.REDIS_TIMEOUT,
                FallbackReason.DEPENDENCY_TIMEOUT,
                FallbackReason.DEADLINE,
                FallbackReason.REDIS_NOT_READY,
                'total',
            ),
            0,
        )
        state.rank_executor = RankExecutor(
            slots,
            min_rank_budget=float(os.getenv('REC_MIN_RANK_BUDGET_S', '0')),
            max_personalized_inflight=personalized,
        )
        try:
            async with conversion_resources(app), lifespan(app):
                state.home_product_windows = load_product_windows(os.getenv('REC_HOME_NEW_PRODUCTS_FILE'))
                state.fallback_refresh = FallbackRefresh(
                    state.fallback, getattr(state, 'read_fallback_object', None),
                    live_publisher=os.getenv('REC_FALLBACK_LIVE_RUN_ID'),
                    day_close_store=getattr(state, 'online_stores', {}).get(0),
                )
                state.fallback_refresh.start()
                try:
                    yield
                finally:
                    await state.fallback_refresh.close()
        finally:
            try:
                await state.rank_executor.close()
            finally:
                metrics.mark_process_dead()

    app = FastAPI(title='Internal recommendation API', openapi_url=None, lifespan=resources)
    if os.getenv("CHAT_ENABLED") == "1":
        from chat_route import prepare, router
        app.state.chat_store = prepare()
        app.include_router(router, dependencies=[Depends(authenticate)])
    app.state.serving_metrics = metrics
    app.add_middleware(RequestTiming, metrics=metrics)
    app.include_router(conversion_router, dependencies=[Depends(authenticate)])
    app.include_router(screen_state_router, dependencies=[Depends(authenticate)])
    app.add_api_route('/internal/model-version/{name}', model_version, methods=['GET'],
                      dependencies=[Depends(authenticate)])
    app.add_api_route('/internal/recommendations', recommend, methods=['POST'])
    app.add_api_route('/internal/recommendations/detail', recommend, methods=['POST'])
    app.add_api_route('/metrics', metrics_endpoint, methods=['GET'])
    return app


app = create_app()
