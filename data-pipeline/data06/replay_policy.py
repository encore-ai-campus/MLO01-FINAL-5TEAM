"""Validate the team replay speed against the decision state's retention."""
from math import isfinite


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
