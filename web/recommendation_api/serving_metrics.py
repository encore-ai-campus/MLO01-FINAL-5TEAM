"""Prometheus metrics for the internal recommendation and conversion API."""

import os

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
        self.recommendations_total = Counter(
            'rec_api_recommendations_total',
            'Successful recommendation responses split by personalized or fallback mode and source.',
            ('mode', 'source'),
            registry=self.registry,
        )
        self.recommendation_fallbacks_total = Counter(
            'rec_api_recommendation_fallbacks_total',
            'Successful fallback recommendation responses split by normalized reason.',
            ('reason',),
            registry=self.registry,
        )

    def observe_request(self, path, status, elapsed_seconds, state):
        """Record latency and, for HTTP 200 recommendation responses, mode/fallback counts."""
        endpoint = endpoint_label(path)
        if endpoint is None:
            return
        self.request_duration.labels(
            endpoint=endpoint,
            status_class=status_class_label(status),
        ).observe(max(0.0, float(elapsed_seconds)))
        if endpoint != 'recommendations' or status != 200 or not isinstance(state, dict):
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
