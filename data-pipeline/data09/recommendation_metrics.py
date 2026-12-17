"""Offline recommendation proxy/observed-demo metrics, with explicit denominators.

Inputs are pinned canonical records, not unparsed wire messages. This module
does not call APIs, produce recommendations, mutate stores, or send alerts.
"""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json


def utc(value):
    value=datetime.fromisoformat(value.replace('Z','+00:00')) if isinstance(value,str) else value
    if not isinstance(value,datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError('A timezone-aware timestamp is required')
    return value.astimezone(timezone.utc)


def identifier(value):
    if value is None or type(value) not in (str,int) or not str(value):
        raise ValueError('Nonempty string/integer identity required')
    return str(value)


def semantic_signature(row,fields):
    values={name:row.get(name) for name in fields}
    for name,value in values.items():
        if isinstance(value,datetime):values[name]=utc(value).isoformat()
    return json.dumps(values,sort_keys=True,default=str,allow_nan=False)


def unique(rows,key_fields,semantic_fields):
    saved={};duplicates=0
    for row in rows:
        if not isinstance(row,dict):raise ValueError('Expected object records')
        key=tuple(row.get(name) for name in key_fields)
        try:hash(key)
        except TypeError:raise ValueError('Invalid record identity') from None
        signature=semantic_signature(row,semantic_fields)
        if key in saved:
            if saved[key][1]!=signature:raise ValueError('Conflicting payload for the same identity')
            duplicates+=1
        else:saved[key]=(row,signature)
    return [row for row,_ in saved.values()],duplicates


def window(at,width):
    if type(width) is not int or width<1:raise ValueError('Use a positive replay-time window')
    start=int(utc(at).timestamp())//width*width
    return datetime.fromtimestamp(start,timezone.utc)


def cohort(row,at,width):
    fallback=row.get('is_fallback')
    if type(fallback) is not bool:raise ValueError('Fallback state must be an explicit boolean')
    model=identifier(row.get('rec_model_version'))
    purpose=row.get('request_purpose')
    purpose=purpose if isinstance(purpose,str) and purpose else 'unknown'
    return (row.get('replay_run_id'),row['source'],model,fallback,purpose,window(at,width).isoformat())


def cohort_row(key,width):
    run,source,model,fallback,purpose,start=key
    return {'replay_run_id':run,'source':source,'rec_model_version':model,'is_fallback':fallback,
            'request_purpose':purpose,'window_start':start,
            'window_end_exclusive':(utc(start)+timedelta(seconds=width)).isoformat()}


def origin_order(row):
    file=row.get('source_file');number=row.get('source_row')
    if not isinstance(file,str) or not file or type(number) is not int or number<0:
        return None
    # Original replay file order is the first tie break; topic position is last.
    partition=row.get('behavior_partition');offset=row.get('behavior_offset')
    if type(partition) is not int or type(offset) is not int or min(partition,offset)<0:
        return (file.encode('utf8'),number)
    return (file.encode('utf8'),number,partition,offset)


def future_view_metrics(requests,events,sessions,*,as_of,window_seconds=3600,top_k=10):
    as_of=utc(as_of);window(as_of,window_seconds)
    if type(top_k) is not int or top_k<1:raise ValueError('Use a positive top K')
    source_requests=[r for r in requests if r.get('source')=='replay']
    ignored=Counter(non_replay_request=len(requests)-len(source_requests))
    source_requests,request_copies=unique(source_requests,('replay_run_id','request_id'),
        ('source','replay_run_id','request_id','session_id','user_id','requested_at','ranked_product_ids',
         'rec_model_version','is_fallback','request_purpose','source_file','source_row','behavior_partition','behavior_offset'))
    session_rows,session_copies=unique(sessions,('replay_run_id','session_id'),
        ('replay_run_id','session_id','user_id','started_at_utc','last_event_at_utc','complete_before_utc','label_status','has_late'))
    session_index={(r.get('replay_run_id'),r.get('session_id')):r for r in session_rows}
    accepted=[];excluded_events=Counter()
    for event in events:
        if event.get('source')!='replay':excluded_events['non_replay']+=1;continue
        if event.get('judge_result')!='passed':excluded_events['not_passed']+=1;continue
        if event.get('event_type')!='view':excluded_events['not_view']+=1;continue
        if utc(event.get('event_time_utc'))>=as_of:excluded_events['not_before_completion']+=1;continue
        identifier(event.get('event_id'))
        accepted.append(event)
    accepted,event_copies=unique(accepted,('replay_run_id','event_id'),
        ('source','replay_run_id','event_id','session_id','user_id','event_time_utc','event_type','product_id','source_file','source_row'))
    views=defaultdict(list)
    for event in accepted:
        views[(event.get('replay_run_id'),event.get('session_id'),str(event.get('user_id')))].append(event)
    for records in views.values():records.sort(key=lambda r:utc(r['event_time_utc']))
    groups=defaultdict(Counter)
    for request in source_requests:
        run=identifier(request.get('replay_run_id'));identifier(request.get('request_id'))
        session_id=identifier(request.get('session_id'));user=identifier(request.get('user_id'))
        at=utc(request.get('requested_at'))
        if at>=as_of:ignored['request_not_before_completion']+=1;continue
        session=session_index.get((run,session_id))
        if session is None:ignored['missing_session']+=1;continue
        if str(session.get('user_id'))!=user:ignored['user_mismatch']+=1;continue
        if session.get('has_late') is not False:ignored['late_or_unknown_session']+=1;continue
        if session.get('label_status')!='confirmed':ignored['open_session']+=1;continue
        start=utc(session.get('started_at_utc'));last=utc(session.get('last_event_at_utc'))
        closed=last+timedelta(minutes=30,seconds=1)
        complete=min(utc(session.get('complete_before_utc')),as_of)
        if complete<=closed:ignored['session_not_mature']+=1;continue
        if not start<=at<closed:ignored['request_outside_session']+=1;continue
        ranked=request.get('ranked_product_ids')
        if not isinstance(ranked,list):raise ValueError('Supply the ordered final recommendation IDs')
        ranked=[identifier(item) for item in ranked]
        if len(set(ranked))!=len(ranked):raise ValueError('Duplicate recommended product')
        if not ranked:ignored['empty_recommendation']+=1;continue
        chosen=set(ranked[:top_k]);future=set();ambiguous=False;snapshot_mismatch=False
        request_order=origin_order(request)
        for event in views[(run,session_id,user)]:
            when=utc(event['event_time_utc'])
            if when<at or when>=closed:continue
            if when>last:snapshot_mismatch=True;break
            if when==at:
                event_order=origin_order(event)
                if request_order is None or event_order is None:
                    ambiguous=True;break
                # Different-length position keys cannot establish a strict order.
                if len(request_order)!=len(event_order):ambiguous=True;break
                if event_order<=request_order:continue
            future.add(identifier(event.get('product_id')))
        if ambiguous:ignored['ambiguous_same_time_order']+=1;continue
        if snapshot_mismatch:ignored['session_snapshot_mismatch']+=1;continue
        counts=groups[cohort(request,at,window_seconds)]
        counts['eligible_requests']+=1
        counts['requests_with_future_view']+=bool(future)
        counts['hit_requests']+=bool(future&chosen)
    result=[]
    for key,counts in sorted(groups.items(),key=lambda pair:str(pair[0])):
        total=counts['eligible_requests'];active=counts['requests_with_future_view'];hit=counts['hit_requests']
        result.append({**cohort_row(key,window_seconds),**dict(counts),
            'requests_without_future_view':total-active,'top_k':top_k,
            'future_view_hit_rate':hit/total,
            'future_view_hit_rate_given_future_view':hit/active if active else None,
            'metric_type':'offline_future_view_proxy_not_ctr'})
    return {'status':'measured' if result else 'no_eligible_requests','groups':result,
            'input_requests':len(requests),'ignored_requests':dict(ignored),'excluded_events':dict(excluded_events),
            'duplicate_requests_removed':request_copies,'duplicate_views_removed':event_copies,
            'duplicate_sessions_removed':session_copies,'as_of_exclusive':as_of.isoformat(),
            'definition_status':'local_draft_pending_metric_agreement'}


def demo_ctr(feedback,*,as_of,window_seconds=3600):
    as_of=utc(as_of);window(as_of,window_seconds)
    ignored=Counter();selected=[]
    for row in feedback:
        if row.get('source') not in ('web','human_demo'):ignored['non_demo_source']+=1;continue
        if row.get('log_type') not in ('impression','click'):ignored['not_exposure_or_click']+=1;continue
        identifier(row.get('log_id'));identifier(row.get('raw_session_id'));identifier(row.get('request_id'))
        identifier(row.get('product_id'))
        if type(row.get('position')) is not int or row['position']<1:raise ValueError('Invalid item rank')
        if utc(row.get('replay_time_utc'))>=as_of:ignored['not_before_replay_boundary']+=1;continue
        utc(row.get('produced_at_utc'))
        selected.append(row)
    selected,copies=unique(selected,('source','replay_run_id','log_id'),
        ('source','replay_run_id','log_id','log_type','impression_id','request_id','raw_session_id','session_id',
         'product_id','position','rec_model_version','is_fallback','request_purpose','replay_time_utc','produced_at_utc'))
    parents={};groups=defaultdict(lambda:{'impressions':set(),'clicked':set(),'requests':set(),'clicked_requests':set(),'click_logs':set()})
    for row in selected:
        if row['log_type']!='impression':continue
        key=(row['source'],row.get('replay_run_id'),row['log_id'])
        group=cohort(row,row['replay_time_utc'],window_seconds)
        parents[key]=(row,group)
        groups[group]['impressions'].add(key)
        groups[group]['requests'].add((row['raw_session_id'],row['request_id']))
    for row in selected:
        if row['log_type']!='click':continue
        parent_key=(row['source'],row.get('replay_run_id'),row.get('impression_id'))
        if parent_key not in parents:ignored['unlinked_click']+=1;continue
        parent,group=parents[parent_key]
        if any(row.get(name)!=parent.get(name) for name in ('raw_session_id','request_id','position')) or identifier(row['product_id'])!=identifier(parent['product_id']):
            ignored['click_context_mismatch']+=1;continue
        if row.get('session_id') is not None and parent.get('session_id') is not None and row['session_id']!=parent['session_id']:
            ignored['click_context_mismatch']+=1;continue
        # Parent exposure owns the model; click's nullable model is not required.
        if row.get('rec_model_version') is not None and row['rec_model_version']!=parent.get('rec_model_version'):
            ignored['click_context_mismatch']+=1;continue
        if utc(row['produced_at_utc'])<utc(parent['produced_at_utc']) or utc(row['replay_time_utc'])<utc(parent['replay_time_utc']):
            ignored['click_before_impression']+=1;continue
        groups[group]['clicked'].add(parent_key)
        groups[group]['click_logs'].add((row['source'],row.get('replay_run_id'),row['log_id']))
        groups[group]['clicked_requests'].add((parent['raw_session_id'],parent['request_id']))
    result=[]
    for key,data in sorted(groups.items(),key=lambda pair:str(pair[0])):
        exposures=len(data['impressions']);clicked=len(data['clicked'])
        requests=len(data['requests']);clicked_requests=len(data['clicked_requests'])
        result.append({**cohort_row(key,window_seconds),'unique_item_impressions':exposures,
            'clicked_item_impressions':clicked,'item_impression_ctr':clicked/exposures,
            'valid_unique_click_logs':len(data['click_logs']),
            'click_events_per_impression':len(data['click_logs'])/exposures,
            'requests_with_impressions':requests,'requests_with_click':clicked_requests,
            'request_click_rate':clicked_requests/requests,
            'metric_type':'observed_demo_screen_ctr_not_production_ctr',
            'observation_status':'observed_so_far'})
    return {'status':'measured' if result else 'no_eligible_impressions','groups':result,
            'ignored_records':dict(ignored),'duplicate_logs_removed':copies,
            'as_of_exclusive':as_of.isoformat(),'definition_status':'local_draft_pending_metric_agreement'}
