"""Runtime rules for replay, live decisions and isolated Redis consumers."""
from math import isfinite
import re


DEFAULT_RETENTION_SECONDS = 10_800
WEB_QUEUE_MAX_SECONDS = 600


def validate_replay_speed(speed, retention_seconds=None):
    if not isfinite(speed) or speed <= 0:
        raise ValueError('Speed must be finite and positive')
    if retention_seconds is not None:
        if retention_seconds < 1:
            raise ValueError('Decision ID retention must be positive')
        if retention_seconds / speed <= WEB_QUEUE_MAX_SECONDS:
            raise ValueError(
                f'Decision ID retention {retention_seconds}s / replay speed {speed:g}x '
                f'must be greater than the {WEB_QUEUE_MAX_SECONDS}s web queue lifetime')
    return speed


def kafka_read_options(*, live_decision=False):
    options = {'kafka.isolation.level': 'read_committed'}
    if live_decision:
        options['kafka.fetch.max.wait.ms'] = '50'
    return options


def redis_group_id(run_id, recovery, override=None):
    default = f'{run_id}-redis-group'
    if override is None:
        return default + (f"-{recovery['generation']}" if recovery else '')
    # A recovered generation must never reuse a trial's previously committed offsets.
    if recovery is not None:
        raise ValueError('Unset DATA06_REDIS_GROUP_ID before recovery')
    if (not re.fullmatch(r'[A-Za-z0-9._-]{1,240}', override)
            or override in ('.', '..', default) or override.startswith(default + '-')):
        raise ValueError('Invalid or conflicting DATA06_REDIS_GROUP_ID')
    return override
