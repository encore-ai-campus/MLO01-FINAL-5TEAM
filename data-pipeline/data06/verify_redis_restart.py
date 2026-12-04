"""Dedicated Redis only: empty first boot, stale RDB, no RDB, DB0/1 contract.

External controller kills only its named disposable Redis and coordinates using
restart-request/down/complete.json. Shared Redis must never be used here.
"""
import argparse
from collections import Counter
from datetime import datetime,timedelta,timezone
import json,os,time
from pathlib import Path
from threading import Thread
from types import SimpleNamespace as Row

from feature_history import advance,HISTORY_SCHEMA
from online_features.daily_interest import publish
from recent_actions import actions_from_history,session_events
from recover_redis import restore_serving_keys
from redis_connection import connect_redis
from redis_recovery_ready import (READY_KEY,READY_FIELDS,latest_sessions,verify_and_publish,
                                 is_ready,verify_databases,run_after_redis_recovery)
from refined import REDIS_APPLY,apply_redis_pipeline,record_session_positions,next_user_state
from stream import spark_session
from user_state_storage import load_user_state


def events(run,live=False):
    start=datetime(2019,11,1,tzinfo=timezone.utc)
    return [Row(source='web',source_file=None,source_row=None,event_seq=i,sequence=i,
      event_id=f'web:{"live" if live else "replay"}:{i}',event_time=(start+timedelta(seconds=i)).isoformat(),
      replay_time_utc=(start+timedelta(seconds=i)).isoformat(),replay_run_id=None if live else run,
      event_type=kind,product_id='100',user_id='43' if live else '42',
      raw_session_id='browser-live' if live else 'browser-replay',user_session='browser',
      session_id='session-live' if live else 'session-replay',origin_partition=0,origin_offset=i,
      refined_partition=0,refined_offset=i,status='accepted') for i,kind in enumerate(('view','cart','purchase'))]


def expected_state(run,rows,revision=None):
    state={}
    for row in rows:state=next_user_state(state,row)
    if not rows:return {}
    actions=actions_from_history(state['history'],rows[-1].session_id)
    state.update(session_purchased=any(e.event_type=='purchase' for e in rows),
                 recent_action_seq=actions[-1]['seq'] if actions else 0)
    last=rows[-1];sid=last.session_id;session='rec:feat:session:'+sid
    expected={session:{'type':'hash','subset':True,'value':{
          'features':json.dumps(state['features']),'feature_revision':revision or f'{run}:0:{last.origin_offset}'}},
      session+':actions':{'type':'list','value':[json.dumps(x) for x in actions_from_history(state['history'],sid)]},
      session+':events':{'type':'list','json_items':True,'value':[json.dumps(x) for x in session_events(state,sid)]},
      session+':recent':{'type':'list','value':['100']},
      f'data06:{run}:user:{last.raw_session_id}':{'type':'string','user_state':True,'value':json.dumps(state)},
      f'rec:feat:current_session:{last.raw_session_id}':{'type':'hash','subset':True,'value':{
          'processed_position':f'{run}:0:{last.origin_offset}','session_id':sid,
          'purchased':str(int(state['session_purchased']))}}}
    if state['session_purchased']:
        purchase=next(e for e in reversed(rows) if e.event_type=='purchase')
        value={'items':json.dumps({'100':datetime.fromisoformat(purchase.event_time).isoformat(timespec='microseconds')}),
               'last_positions':json.dumps({'0':f'{run}:0:{purchase.origin_offset}'})}
        for key in (f'rec:feat:user:{last.user_id}:purchased',f'rec:feat:browser:{last.raw_session_id}:purchased'):
            expected[key]={'type':'hash','subset':True,'json_fields':['items','last_positions'],'value':value}
    return expected


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output',type=Path,required=True);p.add_argument('--redis-url',required=True)
    a=p.parse_args()
    if os.getenv('DATA09_DISPOSABLE_REDIS')!='yes':raise ValueError('Dedicated disposable Redis required')
    out=a.output;out.mkdir(parents=True,exist_ok=True)
    spark=spark_session('data09-ready-contract');spark.sparkContext.setLogLevel('ERROR')
    clients={db:connect_redis(a.redis_url,db=db,socket_timeout=.5) for db in (0,1)}
    daily=connect_redis(a.redis_url,db=0,socket_timeout=.5)
    assert all(c.dbsize()==0 for c in clients.values())
    run='data09-replay';live_run='data09-live';rows=events(run);live_rows=events(live_run,True)
    ttl=3600;requests=Row(ttl=ttl,publish=lambda *_:False)
    def write(db,items):
        c=clients[db];operation_run=run if db==0 else live_run
        result=apply_redis_pipeline(c,c.register_script(REDIS_APPLY),operation_run,items,lambda *_:None,requests=requests)
        record_session_positions(c,operation_run,items,ttl)
        return result
    def manifest(db,expected,identity,*,empty=False):
        return {'db':db,'run_id':run if db==0 else live_run,'replay_run_id':run if db==0 and not empty else '',
          'redis_server_run_id':identity,'writers_paused':True,'checkpoint':str(out/'checkpoint.json'),
          'delta_versions':{'gold_session_feature_empty':0} if empty else {'silver_behavior':0,'gold_session_feature':0,'batch':0},
          'behavior_boundary':{'0':0 if empty else 3},'batch_publication_manifest':str(out/'batch-publication.json'),
          'live_state_policy':'retain_saved_state' if db==1 else None,'live_snapshot_checked':db==1,
          'empty_snapshot_verified':empty,'feature_history_rows':0 if empty else 3,'expected':expected}
    spark.createDataFrame([],HISTORY_SCHEMA).write.format('delta').save(str(out/'gold_session_feature_empty'))
    assert spark.read.format('delta').option('versionAsOf',0).load(str(out/'gold_session_feature_empty')).count()==0
    initial=[]
    for db in (0,1):
        initial.append(manifest(db,{},clients[db].info('server')['run_id'],empty=True))
        assert not is_ready(clients[db],replay_run_id=None)
    first=verify_databases(clients,initial)
    assert all(x['ready'] and x['match_pct']==100 for x in first.values())
    initial_markers={str(db):clients[db].hgetall(READY_KEY) for db in (0,1)}
    assert all(set(v)==READY_FIELDS and v['replay_run_id']=='' for v in initial_markers.values())
    schema=('source string,source_file string,source_row long,event_seq long,sequence long,event_id string,'
      'event_time string,replay_time_utc string,replay_run_id string,event_type string,product_id string,user_id string,'
      'raw_session_id string,user_session string,session_id string,origin_partition int,origin_offset long,'
      'refined_partition int,refined_offset long,status string')
    spark.createDataFrame([r.__dict__ for r in rows],schema).write.format('delta').save(str(out/'silver_behavior'))
    state={};history=[]
    for row in rows:
        event={'replay_run_id':run,'session_id':row.session_id,'behavior_partition':0,'behavior_offset':row.origin_offset,
          'event_id':row.event_id,'event_time_utc':datetime.fromisoformat(row.event_time),'user_id':row.user_id,
          'product_id':row.product_id,'event_type':row.event_type,'sequence':row.sequence,'category_id':'9','price':10.0}
        state=advance(state,event,'1',{},60000,run);history.append(state)
    spark.createDataFrame(history,HISTORY_SCHEMA).write.format('delta').save(str(out/'gold_session_feature'))
    spark.createDataFrame([('42','{"views":1}')],'user_id string,features string').write.format('delta').save(str(out/'batch'))
    rows=[Row(**r.asDict()) for r in spark.read.format('delta').option('versionAsOf',0).load(str(out/'silver_behavior')).orderBy('origin_offset').collect()]
    snapshots=[r.asDict(recursive=True) for r in spark.read.format('delta').option('versionAsOf',0).load(str(out/'gold_session_feature')).collect()]
    latest=latest_sessions(snapshots,run_id=run,version='1',boundary={'0':3})['session-replay']
    expected=expected_state(run,rows,latest['feature_revision'])
    batch=spark.read.format('delta').option('versionAsOf',0).load(str(out/'batch')).first()
    expected['rec:feat:user:v1:42']={'type':'hash','value':{'features':batch.features}}
    (out/'checkpoint.json').write_text(json.dumps({'run_id':run,'behavior_boundary':{'0':3},'refined_boundary':{'0':3}}),encoding='utf-8')
    (out/'batch-publication.json').write_text(json.dumps({'path':str(out/'batch'),'delta_version':0}),encoding='utf-8')
    clients[0].hset(f'rec:clock:{run}','replay_time_utc','2019-11-03T00:00:00Z')
    daily.hset('rec:feat:user:v1:42','features',batch.features)
    assert write(0,rows[:1])==(1,0) and write(1,live_rows[:1])==(1,0)
    clients[0].save()  # Includes the old process's markers and one event in both DBs.
    assert write(0,rows[1:])==(2,0) and write(1,live_rows[1:2])==(1,0)
    report={'complete':False,'pid':os.getpid(),'scope':'actual Redis/Spark/Delta; production writer and reconnect guard; no web/API or Kafka poller',
      'initial_empty_install':first,'initial_markers':initial_markers,'cases':[]}
    for mode in ('stale_rdb','no_rdb'):
        old_id=clients[0].info('server')['run_id'];errors=[];workers=[];worker_results={};started=time.monotonic()
        # All recovery inputs are stored outside Redis before the kill.
        m=manifest(0,expected,old_id)
        (out/'recovery-manifest-db0.json').write_text(json.dumps(m,indent=2),encoding='utf-8')
        def worker(name,client,callback,replay,guard=True):
            def target():
                try:
                    worker_results[name]=(run_after_redis_recovery(client,callback,replay_run_id=replay,poll_seconds=.05)
                                          if guard else callback())
                except BaseException as error:errors.append(name+':'+repr(error))
            t=Thread(target=target,daemon=True);t.start();workers.append(t)
        (out/'restart-request.json').write_text(json.dumps({'case':mode,'old_server_run_id':old_id}),encoding='utf-8')
        deadline=time.monotonic()+120;probed=False
        while not (out/'restart-complete.json').exists():
            if time.monotonic()>deadline:raise TimeoutError('External restart controller missing')
            if not probed and (out/'restart-down.json').exists():
                def pending_write():
                    clients[0].ping();return write(0,rows)
                def daily_write():
                    day=datetime(2019,11,2 if mode=='stale_rdb' else 3,tzinfo=timezone.utc)
                    item=Row(product_id='100',parts=[Row(owner='',views=1,carts=1,last=Row(at=day,partition=0,offset=1,event_type='cart'))])
                    return publish(daily,[Row(user_id='42',items=[item])],cutoff=day,definition_version='1',run_id=run)
                worker('redis_writer',clients[0],pending_write,run)
                worker('daily_publisher',daily,daily_write,run,guard=False)
                time.sleep(.2);assert not worker_results
                (out/'outage-probed.json').write_text('{}',encoding='utf-8');probed=True
            time.sleep(.05)
        assert probed
        new_id=clients[0].info('server')['run_id'];assert new_id!=old_id
        assert all(not is_ready(clients[db],replay_run_id=run if db==0 else None) for db in (0,1))
        assert verify_and_publish(clients[0],m)['reason']=='new_server_requires_fresh_boundary'
        m['redis_server_run_id']=new_id
        before=verify_and_publish(clients[0],m);assert not before['ready'] and before['differences']
        clients[0].hset(f'rec:clock:{run}','replay_time_utc','2019-11-03T00:00:00Z')
        restored=restore_serving_keys(clients[0],run,{},iter(rows),ttl,rows[0].event_time)
        record_session_positions(clients[0],run,rows,ttl)
        daily.hset('rec:feat:user:v1:42','features',batch.features)
        after=verify_and_publish(clients[0],m)
        (out/'last-check.json').write_text(json.dumps(after,indent=2),encoding='utf-8')
        assert after['ready'] and after['match_pct']==100,after
        retained=live_rows[:1] if mode=='stale_rdb' else []
        lm=manifest(1,expected_state(live_run,retained),new_id)
        live_check=verify_and_publish(clients[1],lm);assert live_check['ready']
        # DB1 has no Delta replay/rebuild. Lost live cart is intentionally not resurrected.
        live_before=[json.loads(x)['event_id'] for x in clients[1].lrange('rec:feat:session:session-live:events',0,-1)]
        assert live_before==[x.event_id for x in retained]
        assert write(1,live_rows[2:])==(1,0)
        live_after=[json.loads(x)['event_id'] for x in clients[1].lrange('rec:feat:session:session-live:events',0,-1)]
        assert live_after==[x.event_id for x in [*retained,live_rows[2]]]
        for t in workers:t.join(20)
        assert not errors and all(not t.is_alive() for t in workers),(errors,worker_results)
        assert worker_results=={'redis_writer':(0,3),'daily_publisher':True},worker_results
        internal=load_user_state(clients[0].get(f'data06:{run}:user:browser-replay'))
        assert Counter(x['event_id'] for x in internal['history'])==Counter(x.event_id for x in rows)
        markers={str(db):clients[db].hgetall(READY_KEY) for db in (0,1)}
        assert all(set(v)==READY_FIELDS and v['redis_run_id']==new_id for v in markers.values())
        assert markers['0']['replay_run_id']==run and markers['1']['replay_run_id']==''
        report['cases'].append({'case':mode,'old_redis_run_id':old_id,'new_redis_run_id':new_id,
          'before':before,'after':after,'live_retained_check':live_check,'live_delta_rebuilt':False,
          'live_before_new_action':live_before,'live_after_new_action':live_after,'ready_markers':markers,
          'same_process':os.getpid()==report['pid'],'same_redis_clients':True,'restored_events':restored,
          'redis_missing':0,'redis_duplicates':0,'reapplied_duplicates':0,'delta_input_events':len(rows),
          'delta_input_unique_events':len({r.event_id for r in rows}),'delta_missing':0,'delta_duplicates':0,
          'pending_writer_result':worker_results['redis_writer'],'daily_publisher_resumed':True,
          'restart_and_repair_seconds':round(time.monotonic()-started,3)})
        for name in ('restart-request.json','restart-complete.json','restart-down.json','outage-probed.json'):
            (out/name).unlink(missing_ok=True)
        (out/'progress.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    report['complete']=True
    (out/'verification.json').write_text(json.dumps(report,indent=2),encoding='utf-8')
    print(json.dumps(report),flush=True)
    for c in [*clients.values(),daily]:c.close()
    spark.stop()


if __name__=='__main__':main()
