"""Worker-local refresh and inference resources for the recommendation service."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from contextvars import copy_context
import logging
import math
from threading import Event
from time import monotonic, perf_counter_ns


logger = logging.getLogger('uvicorn.error')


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
        self.slots = asyncio.Semaphore(concurrency)
        self.executor = ThreadPoolExecutor(max_workers=concurrency, thread_name_prefix='rec-rank')

    @contextmanager
    def admission(self):
        """Reserve capacity before Redis or SQL. Only the owning event loop changes the count."""
        if self.max_personalized_inflight == 0:
            yield None
            return
        if self._admitted >= self.max_personalized_inflight:
            raise PersonalizationSkipped('overloaded')
        with ExitStack() as permit:
            self._admitted += 1
            permit.callback(self._release_admission)
            yield permit

    def _release_admission(self):
        self._admitted -= 1

    async def _acquire_slot(self, deadline):
        if self.min_rank_budget == 0:
            await self.slots.acquire()
            return
        now = asyncio.get_running_loop().time()
        latest_start = deadline - self.min_rank_budget
        if now >= deadline:
            raise TimeoutError('Ranking deadline elapsed')
        if now > latest_start:
            raise PersonalizationSkipped('rank_budget')
        try:
            async with asyncio.timeout_at(latest_start):
                await self.slots.acquire()
        except TimeoutError:
            raise PersonalizationSkipped('rank_budget') from None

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
                raise PersonalizationSkipped('rank_budget')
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

    def __init__(self, fallback, read_object, interval=60.0, live_publisher=None):
        self.fallback = fallback
        self.read_object = read_object
        self.interval = interval
        self.context = None
        self.live_publisher = live_publisher
        self.last_replay = None
        self.wake = asyncio.Event()
        self.closing = False
        self.task = None

    def observe(self, run_id, replay_at, mode):
        if mode == 'retained':
            self.context = None
            return
        live = mode == 'live'
        if live:
            run_id = self.live_publisher or self.last_replay
        elif mode == 'replay':
            self.last_replay = run_id
        if not self.read_object or not run_id or not (live or mode == 'replay'):
            return
        changed_run = self.context is None or (self.context[0], self.context[2]) != (run_id, live)
        self.context = (run_id, replay_at, live)
        if changed_run:
            self.wake.set()

    def start(self):
        if self.read_object:
            self.task = asyncio.create_task(self._watch())

    async def _watch(self):
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), timeout=self.interval)
            except TimeoutError:
                pass
            self.wake.clear()
            if self.closing:
                return
            if self.context is None:
                continue
            run_id, replay_at, live = self.context
            try:
                await asyncio.to_thread(self.fallback.refresh, self.read_object, run_id, replay_at, live=live)
            except Exception as exc:
                # A refresh failure leaves the most recent verified snapshot/base eligible.
                logger.warning('fallback_refresh_failed error=%s', type(exc).__name__)

    async def close(self):
        self.closing = True
        self.wake.set()
        if self.task:
            await self.task  # The bounded object-store read finishes before its client is closed.
