"""Use consumed Kafka metadata as authority when a delivery callback omits offset."""
import json


def canonical_receipts(raw_messages, callbacks):
    by_id = {}
    locations = set()
    for row in raw_messages:
        identifier = json.loads(row['value'])['event_id']
        position = row['partition'], row['offset']
        if identifier in by_id or position in locations:
            raise ValueError('Duplicate source event or Kafka location')
        locations.add(position)
        by_id[identifier] = {'event_id': identifier, 'partition': row['partition'],
            'offset': row['offset'], 'broker_ms': row['broker_ms']}
    callback_ids = [row['event_id'] for row in callbacks]
    if len(set(callback_ids)) != len(callback_ids) or set(callback_ids) != set(by_id):
        raise ValueError('Acknowledged event IDs do not match consumed source events')
    missing_offsets = 0
    timestamp_differences = 0
    for callback in callbacks:
        source = by_id[callback['event_id']]
        if callback.get('offset') is None:
            missing_offsets += 1
        elif (callback['partition'], callback['offset']) != (source['partition'], source['offset']):
            raise ValueError('Delivery offset contradicts consumed Kafka metadata')
        timestamp_differences += int(callback.get('broker_ms') != source['broker_ms'])
    return list(by_id.values()), {'callback_offset_missing': missing_offsets,
        'callback_timestamp_differences': timestamp_differences,
        'authoritative_source': 'Kafka metadata persisted by the raw stream, joined by unique event_id'}
