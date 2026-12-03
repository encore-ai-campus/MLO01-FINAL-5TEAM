"""Bounded 556-event replay on a fresh run; no shared Redis writes."""
import argparse
from collections import Counter
import json
from pathlib import Path
import time

from confluent_kafka import Consumer, TopicPartition
from confluent_kafka.admin import NewTopic
import pyarrow.parquet as pq
from redis_connection import connect_redis
from tool_kafka import create_topics, read_snapshot
from user_state_storage import load_user_state


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('mode',choices=('prepare','wait-warm','wait-final','report'))
    p.add_argument('--run',required=True);p.add_argument('--kafka',required=True)
    p.add_argument('--redis-url',required=True);p.add_argument('--output',type=Path,required=True)
    p.add_argument('--workload',type=Path,required=True)
    a=p.parse_args();a.output.mkdir(parents=True,exist_ok=True)
    assert a.run.startswith('vm194-')
    topics=[a.run+'-behavior',a.run+'-clean']
    if a.mode=='prepare':
        create_topics(a.kafka,[NewTopic(t,2,3,config={'message.timestamp.type':'LogAppendTime','min.insync.replicas':'2'}) for t in topics])
        print(json.dumps({'topics':topics,'partitions':2,'replication':3,'acks':'all'}));return
    if a.mode.startswith('wait'):
        target=20 if a.mode=='wait-warm' else 576
        deadline=time.monotonic()+420
        c=Consumer({'bootstrap.servers':a.kafka,'group.id':a.run+'-probe','enable.auto.commit':False})
        try:
            while time.monotonic()<deadline:
                metadata=c.list_topics(timeout=10).topics.get(topics[1])
                count=sum(c.get_watermark_offsets(TopicPartition(topics[1],n),timeout=10)[1] for n in metadata.partitions) if metadata and not metadata.error else 0
                points=[]
                log=a.output/'redis.log'
                for line in log.read_text(errors='replace').splitlines() if log.exists() else []:
                    if line.startswith('DATA06_REDIS_APPLIED '):points.extend(json.loads(line.split(' ',1)[1]))
                if count>=target and len({(x[0],x[1]) for x in points})>=target:
                    print(json.dumps({'clean_records':count,'redis_ack_positions':len(points)}));return
                time.sleep(.5)
        finally:c.close()
        raise TimeoutError('Bounded workload did not drain')
    raw=list(read_snapshot(a.kafka,topics[0],timeout=30));clean=list(read_snapshot(a.kafka,topics[1],timeout=30))
    measured=set(pq.read_table(a.workload,columns=['event_id'])['event_id'].to_pylist())
    assert len(measured)==556
    originals={(r.partition(),r.offset()):(r.timestamp()[1],json.loads(r.value())) for r in raw}
    copies={}
    for record in clean:
        row=json.loads(record.value());copies.setdefault((row['origin_partition'],row['origin_offset']),row)
    assert len(originals)==len(raw)==len(copies)==576
    assert all(row['status']=='accepted' for row in copies.values())
    acks={};physical_acks=[]
    for line in (a.output/'redis.log').read_text(errors='replace').splitlines():
        if line.startswith('DATA06_REDIS_APPLIED '):
            for point in json.loads(line.split(' ',1)[1]):acks[(point[0],point[1])]=point[3];physical_acks.append((point[0],point[1]))
    assert len(acks)==len(physical_acks)==576
    arrival=[];done=[];latencies=[]
    for key,(at,row) in originals.items():
        if row['event_id'] in measured:
            arrival.append(at);done.append(acks[key]);latencies.append(acks[key]-at)
    with connect_redis(a.redis_url,db=0) as c:
        states=[load_user_state(c.get(key)) for key in c.scan_iter(match=f'data06:{a.run}:user:*')]
    ids=Counter(e['event_id'] for s in states for e in s['history'])
    assert ids==Counter(row['event_id'] for _,row in originals.values())
    values=sorted(latencies)
    def percentile(q):return values[__import__('math').ceil(len(values)*q)-1]/1000
    report={'complete':True,'run_id':a.run,'events':556,'warmup':20,'speed':10,
      'kafka_brokers':3,'topic_partitions':2,'state_partitions':2,'executor_slots':2,
      'redis_mode':'Kafka direct, group offsets','checkpoint':'RustFS',
      'delta_during_timed_phase':False,
      'ingress_eps':round(556000/(max(arrival)-min(arrival)),3),
      'redis_effective_eps':round(556000/(max(done)-min(arrival)),3),
      'drain_after_ingress_seconds':round((max(done)-max(arrival))/1000,3),
      'redis_p95_seconds':percentile(.95),'redis_p99_seconds':percentile(.99),
      'raw_records':len(raw),'unique_clean_positions':len(copies),'redis_acks':len(acks),
      'redis_missing':0,'redis_duplicate':0,'cross_key_passed_duplicates':0,
      'decision_statuses':dict(Counter(r['status'] for r in copies.values())),
      'measured_input_event_ids_sha256':__import__('hashlib').sha256('\n'.join(sorted(measured)).encode()).hexdigest()}
    (a.output/'throughput.json').write_text(json.dumps(report,indent=2));print(json.dumps(report))


if __name__=='__main__':main()
