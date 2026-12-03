"""Publish contract-v2 test feedback only to a new, dedicated VM test topic."""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic, sleep
from confluent_kafka import Producer
from confluent_kafka import KafkaException
from confluent_kafka.admin import AdminClient, ConfigResource, NewTopic

p=argparse.ArgumentParser();p.add_argument('run');p.add_argument('kafka');p.add_argument('phase');args=p.parse_args()
topic=args.run+'-feedback'
root=Path('/state/feedback')/args.run;root.mkdir(parents=True,exist_ok=True)
admin=AdminClient({'bootstrap.servers':args.kafka})
if args.phase=='initial':
    admin.create_topics([NewTopic(topic,3,3,config={'message.timestamp.type':'LogAppendTime','min.insync.replicas':'2'})])[topic].result()
    resource=ConfigResource(ConfigResource.Type.TOPIC,topic)
    deadline=monotonic()+30
    while True:
        try:
            cfg=admin.describe_configs([resource])[resource].result(timeout=10)
            meta=admin.list_topics(topic,timeout=10).topics[topic]
            if meta.error:raise KafkaException(meta.error)
            if not all(part.leader>=0 and len(part.isrs)>=2 for part in meta.partitions.values()):
                if monotonic()>=deadline:raise TimeoutError('Feedback topic leaders/ISR not ready')
                sleep(.2);continue
            break
        except KafkaException as error:
            if error.args[0].code() not in (3,5) or monotonic()>=deadline:raise
            sleep(.2)
    assert cfg['message.timestamp.type'].value=='LogAppendTime' and cfg['min.insync.replicas'].value=='2'
    assert all(len(part.replicas)==3 and len(part.isrs)>=2 for part in meta.partitions.values())
    (root/'topic-config.json').write_text(json.dumps({'topic':topic,'partitions':3,'replication':3,
        'min.insync.replicas':2,'message.timestamp.type':'LogAppendTime',
        'isr':{str(k):len(v.isrs) for k,v in meta.partitions.items()}},indent=2))
now=datetime.now(timezone.utc).isoformat()
contexts=[('replay',args.run+'-a'),('replay',args.run+'-b'),('web',None),('loadtest',args.run+'-load')]
rows=[]
for index,(source,run) in enumerate(contexts):
    at='2019-11-17T12:00:00Z' if source=='replay' else now
    for kind in ('impression','click','prediction'):
        row={'schema_version':'2','log_id':args.run+'-'+kind,'log_type':kind,
             'request_id':args.run+'-request-'+str(index),'source':source,'replay_run_id':run,
             'occurred_at':at,'replay_clock_at':at,'produced_at':now,'raw_session_id':'fixture-browser-'+str(index),
             'user_id':None,'session_id':'fixture-session-'+str(index),'feature_revision':f'{args.run}:0:0',
             'feature_as_of_at':at,'rec_model_version':'fixture-only','is_fallback':False}
        if kind in ('impression','click'):
            row.pop('session_id')
            row.update(product_id='2053013555631882655',position=1,impression_id=args.run+'-impression',
                       prediction_id=args.run+'-prediction-'+str(index))
        if kind=='impression':
            row.update(feature_read_at=at,interest7d_as_of_at='2019-11-17T00:00:00Z',
                interest_day_revisions={'2019-11-17':{'run_id':run or 'live-fixture','revision':17+index}})
        if index==2:row['user_id']='web-logged-in-42'
        if kind=='prediction':
            row.update(prediction_id=args.run+'-prediction-'+str(index),conversion_model_version='fixture-only',
                       event_id='fixture-event-'+str(index),sequence=0,event_type='view',
                       input_event_id='fixture-event-'+str(index),input_occurred_at=at,input_version='sequence-input-v1',
                       inputs={'sequence_actions':1,'same_product_view_run':1,'product_switch_rate':0.0,
                               'returned_to_product':0,'last_pair':'start','product_pattern':'A'},
                       status='ok',reason=None,purchase_probability=0.42,coupon_eligible=False,
                       model_format='fixture',model_artifact_sha256='0'*64,model_bundle_sha256='0'*64,
                       coupon_rule_version='fixture',label_version='fixture',coupon_shown=False)
            row['log_id']=row['prediction_id']
            row['request_id']=None
        rows.append(row)
if args.phase=='initial': (root/'fixtures.json').write_text(json.dumps(rows,indent=2),encoding='utf-8')
else: rows=json.loads((root/'fixtures.json').read_text())
producer=Producer({'bootstrap.servers':args.kafka,'acks':'all','enable.idempotence':True})
receipts=[];errors=[]
def delivered(error,message):
    if error: errors.append(str(error));return
    receipts.append({'partition':message.partition(),'offset':message.offset(),'broker_timestamp_ms':message.timestamp()[1]})
for row in rows*(2 if args.phase=='initial' else 1):
    producer.produce(topic,key=row['log_id'],value=json.dumps(row),on_delivery=delivered)
    producer.poll(0)
assert producer.flush(30)==0 and not errors
(root/('producer-'+args.phase+'.json')).write_text(json.dumps({'records':len(receipts),'receipts':receipts},indent=2))
print(json.dumps({'phase':args.phase,'acknowledged':len(receipts),'unique_test_logs':len(rows)}))
