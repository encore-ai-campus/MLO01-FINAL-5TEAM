"""Append-only daily cutoffs for batch workers that run alongside replay."""
from datetime import datetime, timezone
import json
from reco.replay_resume import canonical


def record_boundary(client, context, *, kind, last_event_time=None, emitted=0,
                    end_reason=None, end_limit=None):
    if kind not in ('day_boundary', 'final'):
        raise ValueError('Invalid replay boundary record kind')
    if int(client.connection_pool.connection_kwargs.get('db', 0)) != 0:
        raise ValueError('Replay boundary records require Redis DB 0')
    value = dict(schema_version=1, **context, record_kind=kind,
                 offset_semantics='next_offset_exclusive',
                 last_emitted_event_time_utc=last_event_time,
                 emitted_events_current_process=emitted,
                 input_end_reason=end_reason, configured_end_utc=end_limit)
    key = 'rec:replay:boundaries:' + context['replay_run_id']
    field = context['boundary_time_utc']
    value['recorded_at_utc'] = datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')
    if client.hsetnx(key, field, canonical(value)):
        return value
    existing = json.loads(client.hget(key, field))
    if any(existing.get(k) != v for k, v in value.items() if k != 'recorded_at_utc'):
        raise ValueError('Boundary record changed; never overwrite a published cutoff')
    return existing
