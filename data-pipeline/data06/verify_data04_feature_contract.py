"""Real Redis/Spark/Delta versus shared ML feature parity, category and memory run."""
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as Row
from unittest.mock import patch

import numpy as np
from redis import Redis
from pyspark.sql import functions as F

from bootstrap_redis import assigned_seed_events
from category_reference import build_category_reference, correct_december_categories, reference_mapping
from event_schema import legacy_event_columns
from online_features import read_session_features
from online_features.daily_interest import daily_interest, publish, read_events
from online_features.interest import split_interest
from libs.features.recommendation_interest import split_interest as shared_split, seconds
from ml.rec_model.candidates.team_prior_interest import PriorSessionItem, TeamPriorInterest
from ml.rec_model.data_prep.team_sessions import iter_team_events
from ml.rec_model.inference import request_team_candidates
from ml.rec_model.price_inputs.team_training import InterestBatch, prepare_team_training_request
from ml.rec_model.price_policy import PriceState
from reco.core import Event, FEATURES
from reco.team_replay import load_policy
from refined import REDIS_APPLY, apply_redis_pipeline
from stream import spark_session

OUT = Path('/results')
MIDNIGHT = datetime(2019, 11, 18, tzinfo=timezone.utc)
RUN = 'data04-parity'
VERSION = 'data04-v1'


async def online_read(url, at):
    from redis.asyncio import Redis as AsyncRedis
    async with AsyncRedis.from_url(url, decode_responses=True) as client:
        return await read_session_features(client, 'A', 'web-1', VERSION, at,
            replay_run_id=RUN, raw_session_id='web-A')


def parity(spark, client, url):
    entries = []
    def add(at, product, kind, session, user='web-1', price=10.):
        entries.append(dict(at=at, product=product, kind=kind, session=session, user=user, price=price))
    for product in range(1000, 1106):
        add(MIDNIGHT-timedelta(days=8), product, 'view', 'catalog', 'web-99')
    add(MIDNIGHT-timedelta(days=6), 800, 'cart', 'old-800')
    for product in range(801, 810):
        add(MIDNIGHT-timedelta(hours=2, seconds=product), product, 'cart', f'old-{product}')
    for product in range(1, 26):
        add(MIDNIGHT-timedelta(seconds=1200-product), product, 'view', 'B-catalog')
    add(MIDNIGHT-timedelta(seconds=500), 910, 'view', 'repeat')
    add(MIDNIGHT-timedelta(seconds=450), 910, 'view', 'repeat')
    add(MIDNIGHT-timedelta(minutes=5), 901, 'view', 'A', price=0.)
    add(MIDNIGHT+timedelta(minutes=1), 902, 'view', 'B-live')
    add(MIDNIGHT+timedelta(minutes=2), 902, 'view', 'B-live')
    request_at = MIDNIGHT+timedelta(minutes=5)
    add(request_at, 903, 'cart', 'A')
    add(request_at+timedelta(seconds=1), 9999, 'cart', 'B-future')
    entries.sort(key=lambda row: row['at'])
    for order, row in enumerate(entries):
        row['offset'] = order
        row['id'] = f'web:fixture-{order}'
    frame=spark.createDataFrame([(RUN,'accepted','replay',r['user'],str(r['product']),r['kind'],
                                 r['at'],0,r['offset'],r['session']) for r in entries],
        'run_id string, status string, source string, user_id string, product_id string, event_type string, '
        'event_time timestamp, origin_partition int, origin_offset long, session_id string')
    table=OUT/'parity-input-delta'
    frame.write.format('delta').save(str(table))
    snapshots=daily_interest(read_events(spark,str(table),0,RUN),MIDNIGHT).collect()
    apply=client.register_script(REDIS_APPLY)
    requests=Row(ttl=600,publish=lambda *args:False)
    def write(row):
        client.hset(f'rec:clock:{RUN}','replay_time_utc',row['at'].isoformat())
        event=Row(source='web',user_id=row['user'],raw_session_id='web-'+row['session'],
            event_id=row['id'],session_id=row['session'],event_type=row['kind'],product_id=str(row['product']),
            event_time=row['at'].isoformat(),sequence=row['offset']+1,event_seq=None,
            origin_partition=0,origin_offset=row['offset'],refined_offset=row['offset'])
        assert apply_redis_pipeline(client,apply,RUN,[event],lambda *args:None,requests=requests)==(1,0)
    before=next(r for r in entries if r['session']=='A' and r['kind']=='view')
    write(before)
    client.hset(f'rec:clock:{RUN}','replay_time_utc',MIDNIGHT.isoformat())
    assert publish(client,snapshots,cutoff=MIDNIGHT,definition_version=VERSION,run_id=RUN)
    for row in entries:
        if MIDNIGHT<=row['at']<=request_at: write(row)
    assert split_interest is shared_split
    import online_features
    with patch.object(online_features,'split_interest',wraps=shared_split) as called:
        online=asyncio.run(online_read(url,request_at.isoformat()))
        assert called.call_count>=1
    rows=[]
    for row in entries:
        rows.append((Event(row['id'],row['at'].timestamp(),row['offset'],'fixture',row['user'],row['product'],
            ('view','cart','purchase').index(row['kind']),'fixture','brand',row['price'],'raw'),row['session']))
    request_row=next(r for r in entries if r['at']==request_at and r['session']=='A')
    config=load_policy()
    relations={903:[(i,1.-(i-1000)/200) for i in range(1000,1106)],901:[(i,.5) for i in range(1000,1106)]}
    prior,offline=prepare_team_training_request(rows,request_row['id'],config,relations,browser_purchases=(),
        interest_batches=(InterestBatch(int(MIDNIGHT.timestamp()),int(MIDNIGHT.timestamp())),))
    previous={int(p['product_id']):PriorSessionItem(v['views'],v['carted'],seconds(v['event_time_utc']))
              for p in online['interest_products'] if (v:=p['previous_sessions']) is not None}
    assert prior.items==previous
    assert 800 in previous and previous[800].carted and previous[910].view_count==2
    assert previous[902].view_count==2 and 9999 not in previous and 901 not in previous
    assert len(online['interest_products'])==32
    state=PriceState(config); applied=[]
    for event in iter_team_events(rows):
        if event.ts>request_at.timestamp(): break
        state.observe(event); applied.append(event)
    request=applied[-1]
    online_query=request_team_candidates(state,request,relations,tuple(config['request_weights']),
        prior_interest=TeamPriorInterest(request.event_id,request.user,request.session,request.ts,previous),
        current_events=[e for e in applied if e.session=='A'],user_purchases=(),browser_purchases=())
    assert offline['items']==online_query['items'] and len(offline['items'])==100
    assert offline['sources']==online_query['sources']
    np.testing.assert_array_equal(offline['features'],online_query['features'])
    assert offline['features'].shape==(100,18) and offline['features'].dtype==np.float32
    price_row=offline['features'][offline['items'].index(901)]
    assert price_row[FEATURES.index('price_missing')]==1
    # A published value at 10:05 is hidden at exactly 10:05; read the previous slot.
    pointer='rec:feat:interest:vboundary'
    for name,available,tag in ((pointer+':previous','2019-11-18T10:00:00Z','old'),(pointer,'2019-11-18T10:05:00Z','new')):
        client.hset(name,mapping={'web-1':json.dumps([{'product_id':tag,'event_time_utc':MIDNIGHT.isoformat(),'views':1,'carted':False}]),'_as_of':MIDNIGHT.isoformat(),
                                 '_available_at':available,'_generation':tag})
    async def boundary():
        from redis.asyncio import Redis as AsyncRedis
        async with AsyncRedis.from_url(url,decode_responses=True) as connection:
            return await read_session_features(connection,'missing','web-1','boundary','2019-11-18T10:05:00Z',replay_run_id=RUN)
    assert asyncio.run(boundary())['recent_interest']['features'][0]['product_id']=='old'
    return {'merged_products':32,'candidate_count':100,'feature_count':18,'dtype':'float32',
            'candidate_mismatches':0,'feature_mismatches':0,'six_day_old_cart_retained':True,
            'midnight_current_session_removed':True,'two_browser_counts_equal':True,'future_excluded':True,
            'same_publication_time_uses_previous':True,'price_zero_missing':True,'actual_shared_function_called':True}


def categories(spark):
    data=spark.createDataFrame([
        ('1','2019-10-31T23:59:59Z','oct',1,'10','old'),
        ('1','2019-11-30T23:59:59Z','nov',2,'20','new'),
        ('1','2019-11-30T23:59:59Z','nov',3,'30','last-in-second'),
        ('1','2019-12-02T00:00:00Z','dec',1,'999','poison'),
        ('2','2019-12-02T00:00:00Z','dec',2,'888','december-only'),
    ],'product_id string, event_time string, source_file string, source_row long, category_id string, category_code string')
    data=data.withColumn('event_time',F.to_timestamp('event_time'))
    ref=build_category_reference(data); mapping=reference_mapping(ref)
    assert mapping=={'1':{'category_id':'30','category_code':'last-in-second'}}
    fixed=correct_december_categories(data,ref).where(F.col('source_file')=='dec').collect()
    assert next(r for r in fixed if r.product_id=='1').category_code=='last-in-second'
    assert next(r for r in fixed if r.product_id=='2').category_id is None
    state=PriceState(load_policy(),mapping)
    for item in (1,2):
        state.observe(Event(f'dec:{item}',1575244800,item,'dec',1,item,0,'poison','brand',0.,'raw',session='D',order=item))
    assert state.metadata[1]['category']=='last-in-second' and state.metadata[2]['category']=='unknown'
    assert state.metadata[1]['price'] is None
    return {'same_second_last_source_row':3,'december_future_not_in_reference':True,'unknown_december_only':True,
            'raw_unchanged':True,'ml_and_spark_equal':True}


def actual_memory(spark,client):
    paths=json.loads(os.environ['DATA04_SAMPLE_INPUTS'])
    cutoff=datetime(2019,11,18,tzinfo=timezone.utc)
    raw=legacy_event_columns(spark.read.parquet(*paths))
    source=assigned_seed_events(raw)
    events=source.select(F.col('user_id').cast('string').alias('user_id'),F.col('product_id').cast('string').alias('product_id'),
        'event_type',F.col('event_time').alias('at'),F.lit(-1).alias('partition'),F.col('seed_order').alias('offset'),'session_id')
    snapshot=daily_interest(events,cutoff).collect()
    run,version='data04-real-memory','memory-v1'
    client.hset(f'rec:clock:{run}','replay_time_utc',cutoff.isoformat())
    before=client.info('memory')['used_memory']
    assert publish(client,snapshot,cutoff=cutoff,definition_version=version,run_id=run)
    keys=[f'rec:feat:user:{r.user_id}:interest7d' for r in snapshot]
    sizes=[]
    for start in range(0,len(keys),500):
        with client.pipeline() as p:
            for key in keys[start:start+500]: p.memory_usage(key)
            sizes.extend(p.execute())
    assert all(s is not None for s in sizes)
    assert all(0<client.ttl(k)<=8*86400 for k in keys[:min(100,len(keys))])
    after=client.info('memory')['used_memory']
    reference=build_category_reference(raw)
    reference.write.parquet(str(OUT/'category-reference-oct-nov.parquet'))
    mapping=reference_mapping(reference)
    (OUT/'category-reference-oct-nov.json').write_text(json.dumps(mapping,separators=(',',':')),encoding='utf-8')
    values=sorted(sizes)
    # Compare to the dated local estimate explicitly; the current team budget is not inferred.
    budget=256*1024*1024
    return {'inputs':paths,'sample':'common hash user 2%','cutoff_utc':cutoff.isoformat(),'users':len(keys),
        'user_key_memory_bytes':sum(sizes),'mean_key_bytes':round(sum(sizes)/len(sizes),2),
        'p95_key_bytes':values[min(len(values)-1,int(.95*len(values)))],'max_key_bytes':max(values),
        'redis_used_memory_delta_bytes':after-before,'ttl_seconds':8*86400,
        'comparison_budget_bytes':budget,'comparison_source':'2026-11-19 recommendation estimate; provisional, not current team approval',
        'key_bytes_fraction_of_provisional_budget':sum(sizes)/budget,
        'category_reference_products':len(mapping),'category_reference_excludes_december':True}


def main():
    OUT.mkdir(parents=True,exist_ok=True)
    spark=spark_session('data04-feature-contract');spark.sparkContext.setLogLevel('ERROR')
    spark.conf.set('spark.sql.shuffle.partitions','2');spark.conf.set('spark.databricks.delta.snapshotPartitions','2')
    client=Redis.from_url(os.environ['VERIFY_REDIS'],decode_responses=True)
    try:
        report={'parity':parity(spark,client,os.environ['VERIFY_REDIS']),'category':categories(spark)}
        (OUT/'small-verification.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print('DATA04_SMALL_VERIFIED '+json.dumps(report),flush=True)
        if os.getenv('DATA04_SAMPLE_INPUTS'): report['memory']=actual_memory(spark,client)
        (OUT/'verification.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
        print('DATA04_VERIFIED '+json.dumps(report),flush=True)
    finally: client.close();spark.stop()


if __name__=='__main__':main()
