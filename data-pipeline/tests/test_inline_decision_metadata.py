"""Validation fusion keeps owner, duplicate, late and session rules intact."""
import sys
import unittest
from importlib.util import find_spec
from pathlib import Path
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'data06'))

def run_checks():
    """Processor-level regression using the exact mounted Spark 4.2 Python classes."""
    import json,copy,hashlib
    from datetime import datetime
    from pyspark.sql import Row
    from spark_decision import EventOwners,ActionDecisions,decision_metadata
    from refined import EVENT_FIELDS,ACTION_MESSAGE_FIELDS,INTERACTIVE_REQUIRED
    import event_schema as f
    class Map:
     def __init__(self):self.data={}
     def getValue(self,k):return self.data.get(k)
     def updateValue(self,k,v):self.data[k]=v
     def removeKey(self,k):self.data.pop(k,None)
     def keys(self):return iter(self.data)
    class Value:
     def __init__(self):self.data=None
     def get(self):return self.data
     def update(self,v):self.data=v
    class Handle:
     def __init__(self):self.states={}
     def getMapState(self,name,*args):self.states[name]=Map();return self.states[name]
     def getValueState(self,name,*args):self.states[name]=Value();return self.states[name]
    run='unit-run';ms=1573992000000;at='2019-11-17T12:00:00+00:00'
    base={f.EVENT_ID:'2019-Nov.csv.gz:100',f.USER_ID:'123',f.PRODUCT_ID:1004741,f.EVENT_TYPE:'view',f.EVENT_TIME:at,'source':'2019-Nov.csv.gz','event_seq':100,'replay_run_id':run,'replay_time_utc':at}
    def row(payload,inline,i):
     full={n:None for n in {**EVENT_FIELDS,**ACTION_MESSAGE_FIELDS}};full.update(payload)
     event=Row(**full);group,valid,reason=decision_metadata(event,ms,str(payload.get('raw_session_id') if payload.get('source') in ('web','loadtest') else payload.get(f.USER_ID)),run,0,i,list(payload),False)
     return Row(event=full if inline else event,event_ms=ms,key=str(payload.get('raw_session_id') if payload.get('source') in ('web','loadtest') else payload.get(f.USER_ID)),partition=0,offset=i,broker_ms=ms+i,wire_fields=list(payload),decision_group=None if inline else group,valid_time_ms=None if inline else valid,input_rejection=None if inline else reason,cross_key_duplicate=False)
    web={**{k:None for k in INTERACTIVE_REQUIRED},'schema_version':'1','source':'web','replay_run_id':run,'event_id':'web:11111111-1111-1111-1111-111111111111','raw_session_id':'web-22222222-2222-2222-2222-222222222222','event_time_utc':at,'replay_time_utc':at,'produced_at_utc':at,'sequence':1,'user_id':'web-17','product_id':1004741,'category_id':None,'price':1.0,'event_type':'view'}
    web2={k:v for k,v in web.items() if k not in ('event_time_utc','replay_time_utc','produced_at_utc')};web2.update(schema_version='2',occurred_at=at,replay_clock_at=at,produced_at=at)
    load={**web,'source':'loadtest','event_id':'load:test:1','raw_session_id':'load-test-1','user_id':'load-test-1'}
    checks={}
    for name,payload in [('valid',base),('web_v1',web),('web_v2',web2),('loadtest',load),('bad_id',{**base,f.EVENT_ID:'bad'}),('missing_product',{**base,f.PRODUCT_ID:None}),('wrong_run',{**base,'replay_run_id':'other'})]:
     out=[]
     for inline in (False,True):
      p=EventOwners(10800000,inline,run,False);h=Handle();p.init(h);v=list(p.handleInputRows((0,),iter([row(payload,inline,0)]),None))[0]
      out.append((v.decision_group,v.valid_time_ms,v.input_rejection,v.cross_key_duplicate,copy.deepcopy(p.owners.data),p.clock.get()))
     assert out[0]==out[1],(name,out);checks[name]=True
     if name not in ('valid','web_v1','web_v2','loadtest'):assert not out[1][4] and out[1][5] in (None,(0,)),(name,out)
     else:assert out[1][2] is None,(name,out)
    # Same ID owned by another valid user's group is excluded before ActionDecisions.
    p=EventOwners(10800000,True,run,False);p.init(Handle())
    first=list(p.handleInputRows((0,),iter([row(base,True,0)]),None))[0]
    other=list(p.handleInputRows((0,),iter([row({**base,f.USER_ID:'456'},True,1)]),None))[0]
    assert not first.cross_key_duplicate and other.cross_key_duplicate;checks['cross_key_duplicate']=True
    # Actor's accepted/duplicate/late and exact 30-minute session rules are unchanged.
    p=ActionDecisions(60000,10800000);p.init(Handle());event=dict(first.event);event.pop('_corrupt_record',None)
    a=p.classify(event,ms,0,0,0);assert a[0]=='accepted'
    assert p.classify(event,ms,0,0,0)[0]=='duplicate'
    def changed(seq):return {**event,f.EVENT_ID:'2019-Nov.csv.gz:'+str(seq),'event_seq':seq}
    b=p.classify(changed(101),ms+1800000,0,0,1);assert b[0]=='accepted' and b[2]==a[2]
    c=p.classify(changed(102),ms+3600001,0,0,2);assert c[0]=='accepted' and c[2]!=b[2]
    assert p.classify(changed(103),ms,ms+120000,0,3)[0]=='late'
    checks.update(same_key_duplicate=True,exact_30_minutes=True,over_30_minutes=True,late=True)
    return {'checks':checks,'passed':all(checks.values()),'spark_jvm_started':False}

@unittest.skipUnless(find_spec('pyspark') and find_spec('delta'), 'Run in the team Spark/Delta image')
class InlineMetadataTests(unittest.TestCase):
    def test_first_valid_owner_and_expiry_after_restore(self):
        from unittest.mock import Mock
        from pyspark.sql import Row
        from spark_decision import EventOwners

        def map_state():
            data = {}
            state = Mock()
            state.getValue.side_effect = data.get
            state.updateValue.side_effect = data.__setitem__
            state.keys.side_effect = data.keys
            state.removeKey.side_effect = data.pop
            return state

        owners, expiries = map_state(), map_state()
        clock = Mock()
        clock.get.return_value = None
        handle = Mock()
        handle.getMapState.side_effect = lambda name, *_: {
            'event_owners': owners, 'owner_expiries': expiries,
        }[name]
        handle.getValueState.return_value = clock
        start, ttl = 1572566400000, 10800000

        def event(group, offset, elapsed=0, rejection=None):
            return Row(event={'event_id': 'A', 'replay_time_utc': None},
                       event_ms=start + elapsed, broker_ms=start + offset,
                       partition=offset % 2, offset=offset, decision_group=group,
                       input_rejection=rejection, cross_key_duplicate=False)

        processor = EventOwners(ttl)
        processor.init(handle)
        output = processor.handleInputRows((0,), iter([
            event('bad', 0, rejection='invalid'), event('first', 1),
            event('other', 2), event('first', 3),
        ]), None)
        self.assertEqual(next(output).input_rejection, 'invalid')
        self.assertFalse(next(output).cross_key_duplicate)
        owners.getValue.assert_not_called()
        expiries.getValue.assert_not_called()
        expiries.keys.assert_not_called()
        self.assertEqual([r.cross_key_duplicate for r in output], [True, False])

        # Rebind the persisted states to a new processor at the next batch.
        clock.update.assert_called_once_with((start,))
        clock.get.return_value = clock.update.call_args.args[0]
        restored = EventOwners(ttl)
        restored.init(handle)
        output = restored.handleInputRows((0,), iter([
            event('other', 4, ttl - 1), event('other', 5, ttl), event('first', 6, ttl),
        ]), None)
        self.assertEqual([r.cross_key_duplicate for r in output], [True, False, True])
        self.assertEqual(owners.getValue(('A',)), ('other', start + 2 * ttl))

    def test_processor_contract(self):
        self.assertTrue(run_checks()['passed'])

if __name__ == '__main__':
    unittest.main()
