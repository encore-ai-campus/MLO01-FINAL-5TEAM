"""One visit/outcome policy for the October export and replay result batches."""
from datetime import timedelta
from ml.conversion_model.data_prep.visits import INACTIVITY, Visit


def ordered_visits(events, start, complete_before):
    """Consume user/time/source-row ordered accepted events, retaining repeat actions."""
    current = []
    previous_key = None
    for event in events:
        key = event.user_id, event.time, event.event_id.rsplit(':', 1)[0], event.sequence
        if previous_key is not None and key[0] == previous_key[0] and key[1:] <= previous_key[1:]:
            raise ValueError('Duplicate or nonmonotonic input position')
        previous_key = key
        if not start <= event.time < complete_before:
            continue
        if current and (current[-1].user_id != event.user_id or event.time - current[-1].time > INACTIVITY):
            yield Visit(tuple(current))
            current = []
        current.append(event)
    if current:
        yield Visit(tuple(current))


def visit_result(visit, run_id, complete_before):
    confirmed_at = visit.deadline + timedelta(seconds=1)
    closed = confirmed_at < complete_before
    return {
        'source': 'replay', 'replay_run_id': run_id, 'session_id': visit.visit_id,
        'user_id': visit.events[0].user_id, 'started_at_utc': visit.start,
        'last_event_at_utc': visit.events[-1].time, 'ended_at_utc': visit.deadline if closed else None,
        'first_purchase_at_utc': visit.first_purchase if closed else None,
        'confirmed_at_utc': confirmed_at if closed else None,
        'complete_before_utc': complete_before, 'event_count': len(visit.events),
        'purchased': visit.first_purchase is not None if closed else None,
    }
