"""Durable trial publisher; ambiguous sends are reconciled against Kafka first.

Only trial input/receipt handling changes. Never modifies Spark/Redis/Delta code.
"""
import hashlib,json,sys,time
from datetime import datetime,timezone
from pathlib import Path
import pyarrow.parquet as pq
from confluent_kafka import Consumer,Producer,TopicPartition
from reco.replay_parquet import events_in_order
from redis import Redis

mode,run=sys.argv[1:3]
assert mode in ('warm','work','recover') and run.startswith('vm167day-582ef7cfc0-case')
release=Path('/state/releases')/run.rsplit('-case',1)[0];case=Path('/state/split')/run
out=case/'producer-recovery';out.mkdir(exist_ok=True)
bootstrap='192.168.0.231:9092,192.168.0.230:9092,192.168.0.234:9092';topic=run+'-actions'
client=Redis.from_url('redis://127.0.0.1:16467/0',decode_responses=True)
kind='work' if mode=='recover' else mode
source=release/'input'/(kind+'.parquet');events=list(events_in_order(source));ids={e['event_id'] for e in events}
journal=(out/(kind+'-deliveries.jsonl')).open('a',encoding='utf-8',buffering=1)
policy={'acks':'all','enable.idempotence':True,'partitioner':'murmur2_random','linger.ms':5,
        'delivery.timeout.ms':120000,'request.timeout.ms':30000,'retry.backoff.ms':200,
        'allow.auto.create.topics':False}
producer=Producer({'bootstrap.servers':bootstrap,**policy});deliveries={};errors=[]
def snapshot():
    consumer=Consumer({'bootstrap.servers':bootstrap,'group.id':run+'-reconcile-'+str(time.time_ns()),
        'enable.auto.commit':False,'enable.partition.eof':True,'isolation.level':'read_committed'})
    try:
        meta=consumer.list_topics(topic,timeout=20).topics[topic]
        bounds={p:consumer.get_watermark_offsets(TopicPartition(topic,p),timeout=20,cached=False) for p in meta.partitions}
        if any(low!=0 for low,high in bounds.values()):raise RuntimeError('Source retention prevents exact reconciliation')
        consumer.assign([TopicPartition(topic,p,low) for p,(low,high) in bounds.items()])
        done={p for p,(low,high) in bounds.items() if low==high};by_id={};physical=[];deadline=time.monotonic()+180
        while len(done)<len(bounds):
            if time.monotonic()>deadline:raise TimeoutError('Kafka reconciliation timed out')
            for message in consumer.consume(1000,timeout=1):
                if message.error():
                    if message.error().code()==-191:done.add(message.partition());continue
                    raise RuntimeError(str(message.error()))
                p=message.partition();end=bounds[p][1]
                if message.offset()>=end:done.add(p);continue
                value=json.loads(message.value());assert message.key().decode()==str(value['user_id'])
                receipt={'event_id':value['event_id'],'partition':p,'offset':message.offset(),'broker_ms':message.timestamp()[1]}
                physical.append(receipt);by_id.setdefault(value['event_id'],receipt)
                if message.offset()+1>=end:done.add(p)
        return by_id,physical,{str(p):high for p,(low,high) in bounds.items()}
    finally:consumer.close()

def publish(event, paced=False):
    at=event['event_time'].isoformat();current=client.hget(f'rec:clock:{run}','replay_time_utc')
    if not current or datetime.fromisoformat(at)>datetime.fromisoformat(current):client.hset(f'rec:clock:{run}','replay_time_utc',at)
    value={**event,'event_time':at,'replay_run_id':run,'replay_time_utc':at}
    def delivered(error,message):
        receipt={'event_id':event['event_id'],'at_utc':datetime.now(timezone.utc).isoformat()}
        if error:receipt['error']=str(error);errors.append(receipt)
        else:
            receipt.update(partition=message.partition(),offset=message.offset(),broker_ms=message.timestamp()[1]);deliveries[event['event_id']]=receipt
        journal.write(json.dumps(receipt)+'\n')
    while True:
        try:
            producer.produce(topic,key=str(event['user_id']),value=json.dumps(value),on_delivery=delivered);break
        except BufferError:producer.poll(.2)
    producer.poll(0)

started=time.monotonic();wall_start=time.time_ns()//1_000_000
existing,physical,bounds=snapshot()
remaining=[event for event in events if event['event_id'] not in existing]
recovered=mode=='recover' or len(remaining)!=len(events)
(out/(kind+'-start.json')).write_text(json.dumps({'mode':mode,'expected':len(events),'already_in_kafka':len(ids&set(existing)),
    'missing_before':len(remaining),'physical_messages_before':len(physical),'policy':policy,'at_utc':datetime.now(timezone.utc).isoformat()},indent=2))
anchor=events[0]['event_time'].timestamp()
started=time.monotonic()
for event in remaining:
    if kind=='work' and not recovered:
        due=started+(event['event_time'].timestamp()-anchor)/10
        while time.monotonic()<due:producer.poll(min(.02,max(0,due-time.monotonic())))
    publish(event)
deadline=time.monotonic()+150
while len(producer) and time.monotonic()<deadline:producer.poll(.2)
if len(producer):raise TimeoutError('Publisher queue still active: retry only after Kafka reconciliation')
for attempt in range(4):
    existing,physical,bounds=snapshot();missing=ids-set(existing)
    if not missing:break
    journal.write(json.dumps({'reconcile_attempt':attempt+1,'missing':len(missing),'at_utc':datetime.now(timezone.utc).isoformat()})+'\n')
    for event in events:
        if event['event_id'] in missing:publish(event)
    deadline=time.monotonic()+150
    while len(producer) and time.monotonic()<deadline:producer.poll(.2)
    if len(producer):raise TimeoutError('Retry queue still active; do not blind-resend')
else:raise RuntimeError('Missing events remain after bounded reconciliation attempts')
assert not missing
receipt={'events':[existing[event['event_id']] for event in events],
    'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'producer_start_ms':wall_start,
    'producer_end_ms':time.time_ns()//1_000_000,'speed':10 if kind=='work' else 'warmup-unpaced',
    'receipt_origin':'fixed Kafka read_committed snapshot; not fabricated callback ACKs',
    'producer_policy':policy,'recovered':recovered,'missing_before':len(remaining),
    'delivery_callback_errors':errors,'physical_source_events':len(physical),'source_unique_events':len(existing),
    'source_duplicate_deliveries':len(physical)-len(existing),'end_offsets':bounds}
temp=case/(kind+'-receipts.tmp');temp.write_text(json.dumps(receipt,indent=2));temp.replace(case/(kind+'-receipts.json'))
(out/(kind+'-complete.json')).write_text(json.dumps({k:v for k,v in receipt.items() if k!='events'},indent=2))
print(json.dumps({'run_id':run,'mode':mode,'missing_before':len(remaining),'missing_after':0,
    'source_unique_events':len(existing),'physical_source_events':len(physical),
    'source_duplicate_deliveries':receipt['source_duplicate_deliveries'],'policy':policy}),flush=True)
journal.close();client.close()
