"""Prometheus metrics for the internal recommendation and conversion API."""

import os
from contextlib import contextmanager
from time import perf_counter
from pathlib import Path
import re
import sys
import tempfile

# prometheus_client selects MultiProcessValue at import time if the env key exists at all,
# even when set to an empty string; clear empty/blank values before importing it.
for _env_name in ('PROMETHEUS_MULTIPROC_DIR', 'prometheus_multiproc_dir'):
    if _env_name in os.environ and not os.environ[_env_name].strip():
        os.environ.pop(_env_name, None)

from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, Counter, Histogram, generate_latest, multiprocess

from serving_tasks import FALLBACK_REASONS


DURATION_BUCKETS = (0.005, 0.01, 0.02, 0.035, 0.05, 0.075, 0.1, 0.15, 0.25, 0.5, 1.0, 2.5, 5.0)
TRACKED_ENDPOINTS = {
    '/internal/recommendations': 'recommendations',
    '/internal/recommendations/detail': 'recommendations',
    '/internal/conversion-predictions': 'conversion_predictions',
}
VALID_SOURCES = frozenset({'web', 'replay', 'loadtest'})


def _multiproc_dir():
    """Return the configured multiprocess directory when non-empty, else an empty string."""
    return (os.environ.get('PROMETHEUS_MULTIPROC_DIR') or os.environ.get('prometheus_multiproc_dir') or '').strip()


def endpoint_label(path):
    """Map tracked internal API paths to bounded endpoint labels."""
    return TRACKED_ENDPOINTS.get(path)


def status_class_label(status):
    """Group HTTP status codes into bounded Prometheus label values."""
    if status == 499:
        return '499'
    if 200 <= status < 300:
        return '2xx'
    if 400 <= status < 500:
        return '4xx'
    return '5xx'


def source_label(payload):
    """Normalize recommendation traffic source to a fixed label set."""
    if isinstance(payload, dict):
        if 'source' not in payload or payload['source'] is None:
            return 'web'
        source = payload['source']
        if isinstance(source, str) and source in VALID_SOURCES:
            return source
    return 'unknown'


def fallback_reason_label(reason):
    """Normalize fallback reasons so unexpected exception names map to other."""
    if isinstance(reason, str) and reason in FALLBACK_REASONS:
        return reason
    return 'other'


@contextmanager
def measure_stage(request, stage):
    """Store only the fixed stage names used by the serving code."""
    started = perf_counter()
    try:
        yield
    except BaseException as exc:
        # A deadline can cancel the task inside a stage before becoming TimeoutError.
        request.state.failure_stage = stage
        request.state.failure_error = type(exc).__name__
        raise
    finally:
        timings = getattr(request.state, 'stage_seconds', None)
        if timings is None:
            request.state.stage_seconds = timings = {}
        timings[stage] = timings.get(stage, 0.0) + perf_counter() - started


class ServingMetrics:
    """Own and render Prometheus metrics for recommendation and conversion serving."""

    def __init__(self):
        multiproc_dir = _multiproc_dir()
        if multiproc_dir:
            os.makedirs(multiproc_dir, exist_ok=True)
        self.registry = CollectorRegistry()
        self.request_duration = Histogram(
            'rec_api_request_duration_seconds',
            'Request duration in seconds for internal recommendation and conversion endpoints.',
            ('endpoint', 'status_class'),
            buckets=DURATION_BUCKETS,
            registry=self.registry,
        )
        self.stage_duration = Histogram(
            'rec_api_recommendation_stage_duration_seconds',
            'Time spent in each executed recommendation stage, including interrupted stages.',
            ('stage',), buckets=DURATION_BUCKETS, registry=self.registry,
        )
        self.recommendations_total = Counter(
            'rec_api_recommendations_total',
            'Successful recommendation responses by mode and source, excluding validated home_popular requests.',
            ('mode', 'source'),
            registry=self.registry,
        )
        self.recommendation_fallbacks_total = Counter(
            'rec_api_recommendation_fallbacks_total',
            'Successful fallback recommendation responses by reason, excluding validated home_popular requests.',
            ('reason',),
            registry=self.registry,
        )
        self.recommendation_rejections = Counter(
            'rec_api_recommendation_rejections_total',
            'Authenticated recommendation requests rejected at capacity before reading the body.',
            registry=self.registry,
        )

    def observe_request(self, path, status, elapsed_seconds, state):
        """Record request latency, capacity rejections and successful recommendation modes."""
        endpoint = endpoint_label(path)
        if endpoint is None:
            return
        if (endpoint == 'recommendations' and status == 503 and isinstance(state, dict)
                and state.get('ranking_mode') == 'rejected'):
            self.recommendation_rejections.inc()
        self.request_duration.labels(
            endpoint=endpoint,
            status_class=status_class_label(status),
        ).observe(max(0.0, float(elapsed_seconds)))
        if endpoint == 'recommendations' and isinstance(state, dict):
            for stage, duration in state.get('stage_seconds', {}).items():
                if stage in ('session', 'relations', 'candidate_inputs', 'ranking', 'detail_purchases', 'detail_catalog'):
                    self.stage_duration.labels(stage=stage).observe(duration)
        if endpoint != 'recommendations' or status != 200 or not isinstance(state, dict):
            return
        # This separately requested home shelf is intentional popularity, not
        # a failed personalization attempt. Exclude both ratio counters while
        # retaining the same HTTP latency labels and feedback is_fallback value.
        if state.get('request_purpose') == 'home_popular':
            return
        source = source_label(state.get('payload'))
        is_fallback = state.get('is_fallback')
        if is_fallback is True:
            self.recommendations_total.labels(mode='fallback', source=source).inc()
            reason = fallback_reason_label(state.get('fallback_reason') or state.get('result_reason'))
            self.recommendation_fallbacks_total.labels(reason=reason).inc()
        elif is_fallback is False:
            self.recommendations_total.labels(mode='personalized', source=source).inc()

    def render(self):
        """Render metrics in Prometheus text exposition format."""
        if _multiproc_dir():
            registry = CollectorRegistry()
            multiprocess.MultiProcessCollector(registry)
            return generate_latest(registry), CONTENT_TYPE_LATEST
        return generate_latest(self.registry), CONTENT_TYPE_LATEST

    def mark_process_dead(self):
        """Notify prometheus_client multiprocess storage when a worker process exits."""
        if _multiproc_dir():
            multiprocess.mark_process_dead(os.getpid())


def initialize_multiprocess_storage():
    """Lease one API directory before clearing stale metrics; caller owns the lock."""
    configured = _multiproc_dir()
    if not configured:
        return None
    directory = Path(configured)
    directory.mkdir(parents=True, exist_ok=True)
    # The Linux container keeps this descriptor open through exec and throughout
    # the API master's lifetime. PID reuse therefore cannot preserve old counters.
    import fcntl
    lock = (directory / '.serving-metrics.lock').open('a+')
    try:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError('PROMETHEUS_MULTIPROC_DIR is already owned by another API process') from error
        with tempfile.TemporaryFile(dir=directory):
            pass
        for entry in directory.iterdir():
            if re.fullmatch(r'(?:counter|histogram|summary|gauge_[a-z]+)_[0-9]+\.db', entry.name) and entry.is_file():
                entry.unlink()
        return lock
    except BaseException:
        lock.close()
        raise


if __name__ == '__main__':
    if len(sys.argv) < 2:
        raise SystemExit('Usage: python -m serving_metrics <server executable> [arguments]')
    startup_lock = initialize_multiprocess_storage()
    if startup_lock is not None:
        os.set_inheritable(startup_lock.fileno(), True)
    try:
        os.execvp(sys.argv[1], sys.argv[1:])
    except BaseException:
        if startup_lock is not None:
            startup_lock.close()
        raise
