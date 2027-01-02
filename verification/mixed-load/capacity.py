"""Descriptor budget for one isolated generator process."""

import os
import sys

RATES = dict(new=53, view=210, detail=190, home=4.75, list=9.5)
LIMITS = dict(new=160, view=640, detail=576, home=96, list=48)
POOL = dict(
    limit=sum(LIMITS.values()), limit_per_host=sum(LIMITS.values()), keepalive_timeout=3
)


def target_limit(soft, hard, opened):
    need = opened + POOL["limit"] + 128
    if soft == -1 or soft >= need:
        return soft
    if hard != -1 and hard < need:
        raise RuntimeError(f"nofile hard={hard} below required={need}, no load sent")
    target = max(4096, need)
    return target if hard == -1 else min(target, hard)


def reserve():
    if not sys.platform.startswith("linux"):
        return None
    import resource

    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = target_limit(soft, hard, len(os.listdir("/proc/self/fd")))
    if target != soft:
        resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
    return soft, resource.getrlimit(resource.RLIMIT_NOFILE)[0], POOL["limit"]
