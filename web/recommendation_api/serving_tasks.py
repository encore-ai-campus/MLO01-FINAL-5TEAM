"""Worker-local refresh and inference resources for the recommendation service."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, asynccontextmanager
from contextvars import copy_context
import logging
import math
from threading import Event
from time import monotonic, perf_counter_ns

from fallback_popularity import utc_time, valid_publisher_run


logger = logging.getLogger('uvicorn.error')


class FallbackReason:
    """Single source of truth for bounded fallback reason labels and responses."""

    SCREEN_REQUESTED_POPULAR = 'screen_requested_popular'
    BUNDLE_UNAVAILABLE = 'bundle_unavailable'
    PERSONALIZATION_UNAVAILABLE = 'personalization_unavailable'
    CLOCK_UNAVAILABLE = 'clock_unavailable'
    NO_SESSION = 'no_session'
    ACTION_PENDING = 'action_pending'
    ACTION_NOT_APPLIED = 'action_not_applied'
    OVERLOADED = 'overloaded'
    RANK_BUDGET = 'rank_budget'
    REDIS_NOT_READY = 'redis_not_ready'
    REDIS_TIMEOUT = 'redis_timeout'
    FEATURE_STORE_UNAVAILABLE = 'feature_store_unavailable'
    INVALID_SESSION_FEATURES = 'invalid_session_features'
    SESSION_CHANGED = 'session_changed'
    EMPTY_SESSION_EVENTS = 'empty_session_events'
    INCOMPLETE_SESSION_HISTORY = 'incomplete_session_history'
    SESSION_FEATURES_UNAVAILABLE = 'session_features_unavailable'
    CANDIDATE_BATCH_CHANGED = 'candidate_batch_changed'
    CATALOG_UNAVAILABLE = 'catalog_unavailable'
    ANCHOR_PRODUCT_UNAVAILABLE = 'anchor_product_unavailable'
    CANDIDATE_FEATURES_UNAVAILABLE = 'candidate_features_unavailable'
    POPULARITY_BATCH_MISMATCH = 'popularity_batch_mismatch'
    DETAIL_CONTEXT_MISMATCH = 'detail_context_mismatch'
    DETAIL_NO_NEIGHBORS = 'detail_no_neighbors'
    DETAIL_INPUTS_UNAVAILABLE = 'detail_inputs_unavailable'
    RANKING_INPUTS_UNAVAILABLE = 'ranking_inputs_unavailable'
    RANKING_UNAVAILABLE = 'ranking_unavailable'
    NO_RECOMMENDATIONS = 'no_recommendations'
    DEADLINE = 'deadline'
    DEPENDENCY_TIMEOUT = 'dependency_timeout'


FALLBACK_REASONS = frozenset(
    value
    for name, value in vars(FallbackReason).items()
    if not name.startswith('_') and isinstance(value, str)
)


class PersonalizationSkipped(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class RankExecutor:
    def __init__(self, concurrency, *, min_rank_budget=0.0, max_personalized_inflight=0):
        if not math.isfinite(min_rank_budget) or min_rank_budget < 0:
            raise ValueError('REC_MIN_RANK_BUDGET_S must be finite and nonnegative')
        if max_personalized_inflight < 0:
            raise ValueError('REC_MAX_PERSONALIZED_INFLIGHT must be nonnegative')
        self.min_rank_budget = min_rank_budget
        self.max_personalized_inflight = max_personalized_inflight
        self._admitted = 0
        self._available = asyncio.Event()
        self._waiting = 0
        self.slots = asyncio.Semaphore(concurrency)
        self.executor = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix='rec-rank')

    @contextmanager
    def admission(self):
        """Reserve capacity before Redis or SQL. Only the owning event loop changes the count."""
        if self.max_personalized_inflight == 0:
            yield None
            return
        if self._admitted >= self.max_personalized_inflight:
            raise PersonalizationSkipped(FallbackReason.OVERLOADED)
        with ExitStack() as permit:
            self._admitted += 1
            permit.callback(self._release_admission)
            yield permit

    async def _wait_for_detail(self, limit):
        if self._waiting >= limit:
            raise PersonalizationSkipped(FallbackReason.OVERLOADED)
        self._waiting += 1
        try:
            async with asyncio.timeout(0.035):
                while self._admitted >= limit:
                    self._available.clear()
                    await self._available.wait()
        except TimeoutError:
            raise PersonalizationSkipped(FallbackReason.OVERLOADED) from None
        finally:
            self._waiting -= 1

    @asynccontextmanager
    async def detail_slot(self):
        limit = self.max_personalized_inflight
        if limit and self._admitted >= limit:
            await self._wait_for_detail(limit)
        with self.admission():
            yield

    def _release_admission(self):
        self._admitted -= 1
        if self._waiting:
            self._available.set()

    async def _acquire_slot(self, deadline):
        if self.min_rank_budget == 0:
            await self.slots.acquire()
            return
        now = asyncio.get_running_loop().time()
        latest_start = deadline - self.min_rank_budget
        if now >= deadline:
            raise TimeoutError('Ranking deadline elapsed')
        if now > latest_start:
            raise PersonalizationSkipped(FallbackReason.RANK_BUDGET)
        try:
            async with asyncio.timeout_at(latest_start):
                await self.slots.acquire()
        except TimeoutError:
            raise PersonalizationSkipped(FallbackReason.RANK_BUDGET) from None

    async def run(self, request, deadline, rank, bundle, snapshot, rows, *, admission=None):
        state = request.state
        state.rank_submit_ns = perf_counter_ns()
        await self._acquire_slot(deadline)
        loop = asyncio.get_running_loop()
        stopped = Event()
        sampled_at = monotonic()
        loop_at = loop.time()
        expires = sampled_at + (deadline - loop_at)
        # Translate both loop deadlines separately to preserve an exact minimum-budget start.
        latest_start = sampled_at + ((deadline - self.min_rank_budget) - loop_at)

        def invoke():
            now = monotonic()
            if stopped.is_set() or now >= expires:
                raise TimeoutError('Ranking deadline elapsed')
            # A start exactly at the minimum remaining budget is eligible.
            if now > latest_start:
                raise PersonalizationSkipped(FallbackReason.RANK_BUDGET)
            state.rank_start_ns = perf_counter_ns()
            try:
                return rank(bundle, snapshot, rows)
            finally:
                state.rank_end_ns = perf_counter_ns()

        try:
            future = loop.run_in_executor(self.executor, copy_context().run, invoke)
        except BaseException:
            self.slots.release()
            raise

        # Once submitted, the native job owns the admission until it finishes, even on disconnect.
        native_permit = admission.pop_all() if admission is not None else None

        def release(future):
            self.slots.release()
            if native_permit is not None:
                native_permit.close()
            if not future.cancelled():
                future.exception()  # Also retrieve failures when the client has already gone.

        future.add_done_callback(release)
        try:
            # Cancelling the caller cannot interrupt native code. Hold its slot until it really finishes.
            return await asyncio.shield(future)
        finally:
            stopped.set()
            state.rank_resume_ns = perf_counter_ns()

    async def close(self):
        await asyncio.to_thread(self.executor.shutdown, wait=True, cancel_futures=True)


class FallbackRefresh:
    """Refresh the active replay outside requests. Readers always apply their own replay cutoff."""

    def __init__(self, fallback, read_object, interval=60.0, live_publisher=None, *, day_close_store=None):
        self.fallback = fallback
        self.read_object = read_object
        self.day_close_store = day_close_store
        self.interval = interval
        self.context = None
        self.live_publisher = live_publisher
        self.last_replay = None
        self.last_replay_at = None
        self.wake = asyncio.Event()
        self.closing = False
        self.task = None
        self.next_poll = 0.0

    def observe(self, run_id, replay_at, mode):
        if mode == 'retained':
            self.context = None
            return
        live = mode == 'live'
        if live:
            run_id = self.live_publisher or self.last_replay
            # Bind live reads immediately, before any Redis or object-store await.
            self.fallback.live_run_id = run_id
        if not self.read_object or not valid_publisher_run(run_id) or not (live or mode == 'replay'):
            return
        if not live:
            try:
                observed_at = utc_time(replay_at)
            except (ValueError, TypeError, OverflowError):
                return
            if run_id != self.last_replay or self.last_replay_at is None:
                self.last_replay_at = observed_at
            else:
                self.last_replay_at = max(self.last_replay_at, observed_at)
            self.last_replay = run_id
            # Old requests still select their own safe snapshot, but cannot rewind
            # the shared background publication after a newer request was observed.
            replay_at = self.last_replay_at
        changed_run = self.context is None or (self.context[0], self.context[2]) != (run_id, live)
        self.context = (run_id, replay_at, live)
        if changed_run:
            self.wake.set()

    def start(self):
        if self.read_object:
            if self.day_close_store is not None:
                self.wake.set()
            self.task = asyncio.create_task(self._watch())

    async def _refresh(self, run_id, replay_at, live):
        manifest = None
        if self.day_close_store is not None:
            # The atomic day-close publication is in replay DB 0, including when
            # live screens use the last replay. Never fall through to a stale S3 manifest.
            self.fallback.retain_eligible(run_id, replay_at, live=live)
            manifest = await self.day_close_store.get(f'rec:day-close:{run_id}:manifest')
            if manifest is None:
                return False  # No day has been published yet, or Redis is recovering.
        return await asyncio.to_thread(
            self.fallback.refresh, self.read_object, run_id, replay_at, live=live, manifest_json=manifest,
        )

    async def _active_clock(self):
        if self.day_close_store is None:
            return None
        fields = await self.day_close_store.hmget(
            'rec:clock:current', 'status', 'replay_run_id', 'replay_time_utc',
        )
        if not isinstance(fields, (list, tuple)) or len(fields) != 3:
            return None
        status, run_id, at = fields
        if status not in ('replaying', 'waiting_daily_batch', 'operator_paused'):
            return None
        if not valid_publisher_run(run_id):
            return None
        return run_id, utc_time(at), False

    async def _poll(self, requested):
        # DB 0 is authoritative even before the first HTTP request. Retry a
        # missing day on the next clock tick, including after the replay resumes.
        active = await self._active_clock()
        context = active or self.context
        if context is None:
            return
        if active:
            run_id, at, _ = active
            snapshot = self.fallback.snapshot_for(run_id, at)
            if snapshot.run != run_id or utc_time(snapshot.cutoff).date() != at.date():
                requested = True
        if requested or monotonic() >= self.next_poll:
            await self._refresh(*context)
            self.next_poll = monotonic() + self.interval

    async def _watch(self):
        tick = min(1.0, self.interval) if self.day_close_store is not None else self.interval
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=tick)
            except TimeoutError:
                pass
            requested = self.wake.is_set()
            self.wake.clear()
            if self.closing:
                return
            try:
                await self._poll(requested)
            except Exception as exc:
                # A refresh failure leaves the most recent verified snapshot/base eligible.
                logger.warning('fallback_refresh_failed error=%s', type(exc).__name__)

    async def close(self):
        self.closing = True
        self.wake.set()
        if self.task:
            await self.task  # The bounded object-store read finishes before its client is closed.
