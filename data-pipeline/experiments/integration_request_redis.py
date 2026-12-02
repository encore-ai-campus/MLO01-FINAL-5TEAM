"""Apply a fixed request's event prefix using the local Redis worker's state and write logic."""
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import redis

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from refined import REDIS_APPLY, next_user_state


def run(events):
    key = f"data06:integration-{uuid4().hex}:user:{events[-1]['user_id']}"
    with redis.Redis.from_url('redis://127.0.0.1:6379', decode_responses=True, socket_timeout=5) as client:
        apply = client.register_script(REDIS_APPLY)
        state = None
        before = None
        try:
            for offset, row in enumerate(events):
                before = json.loads(state) if state else None
                event = SimpleNamespace(**row, origin_partition=0, origin_offset=offset, refined_offset=offset)
                updated = json.dumps(next_user_state(before or {}, event))
                if apply(keys=[key], args=[0, offset, state or '', updated]) != 1:
                    raise ValueError(f'Failed to apply event {event.event_id}')
                state = updated
            stored = client.get(key)
            if stored != state:
                raise ValueError('Redis state differs from the last applied state')
            # Keep the original fixed-request bundle reproducible with its historical projection.
            after = json.loads(stored)
            for snapshot in (before, after):
                if snapshot is not None:
                    snapshot.pop('history', None)
                    snapshot['event_time'] = snapshot['event_time'].replace('Z', '+00:00')
            return {'redis_version': client.info('server')['redis_version'],
                    'before_request': before, 'after_request': after}
        finally:
            client.delete(key)


if __name__ == '__main__':
    print(json.dumps(run(json.load(sys.stdin))))
