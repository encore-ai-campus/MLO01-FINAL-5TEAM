"""Compare unique source IDs and all physical Kafka positions independently."""
import json

def canonical_receipts(raw_messages, callbacks):
    positions={};by_id={}
    for row in raw_messages:
        value=json.loads(row['value']);event_id=value['event_id'];position=(row['partition'],row['offset'])
        if position in positions:raise ValueError('Duplicate physical Kafka position in raw Delta')
        receipt={'event_id':event_id,'partition':row['partition'],'offset':row['offset'],'broker_ms':row['broker_ms']}
        positions[position]=receipt;by_id.setdefault(event_id,[]).append(receipt)
    ids=[r['event_id'] for r in callbacks]
    if len(set(ids))!=len(ids) or set(ids)!=set(by_id):raise ValueError('Source event IDs differ from delivery reconciliation')
    differences=0
    for callback in callbacks:
        candidates=by_id[callback['event_id']]
        matched=[r for r in candidates if (r['partition'],r['offset'])==(callback['partition'],callback['offset'])]
        if len(matched)!=1:raise ValueError('Reconciled offset differs from raw Delta')
        differences+=int(matched[0]['broker_ms']!=callback['broker_ms'])
    return list(positions.values()),{'callback_offset_missing':0,'callback_timestamp_differences':differences,
        'physical_source_events':len(positions),'unique_source_event_ids':len(by_id),
        'duplicate_source_deliveries':len(positions)-len(by_id),
        'authoritative_source':'Kafka read_committed snapshot and raw Delta at every original partition/offset; source IDs counted separately'}
