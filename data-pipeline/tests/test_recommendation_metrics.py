import copy
from datetime import datetime,timedelta,timezone
from pathlib import Path
import sys
import unittest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'data09'))
from recommendation_metrics import future_view_metrics,demo_ctr

START=datetime(2019,11,1,tzinfo=timezone.utc)
WALL=datetime(2026,12,10,tzinfo=timezone.utc)
ASOF=START+timedelta(hours=2)


def future_fixture():
    session={'replay_run_id':'r','session_id':'s','user_id':'42','started_at_utc':START,
        'last_event_at_utc':START+timedelta(seconds=40),'complete_before_utc':ASOF,
        'label_status':'confirmed','has_late':False}
    requests=[{'source':'replay','replay_run_id':'r','request_id':f'r{i}','session_id':'s','user_id':'42',
        'requested_at':START+timedelta(seconds=i*10),'ranked_product_ids':[str(i*100+1),str(i*100+2)],
        'rec_model_version':'m','is_fallback':False,'source_file':'2019-Nov.csv.gz','source_row':i*10}
        for i in range(1,5)]
    events=[{'source':'replay','replay_run_id':'r','session_id':'s','user_id':'42','event_id':f'e{i}',
        'event_type':'view','judge_result':'passed','product_id':product,
        'event_time_utc':START+timedelta(seconds=second),'source_file':'2019-Nov.csv.gz','source_row':i}
        for i,(second,product) in enumerate([(15,'101'),(25,'999'),(35,'301')])]
    return requests,events,[session]


def demo_fixture():
    impressions=[]
    for i in range(1,6):
        impressions.append({'log_type':'impression','log_id':f'i{i}','impression_id':None,'source':'web',
            'replay_run_id':'r','raw_session_id':'browser','request_id':'a' if i<=3 else 'b',
            'position':i if i<=3 else i-3,'product_id':str(100+i),'rec_model_version':'m',
            'is_fallback':False,'replay_time_utc':START,'produced_at_utc':WALL})
    clicks=[]
    for i in (1,2,4):
        parent=impressions[i-1]
        clicks.append({**parent,'log_type':'click','log_id':f'c{i}','impression_id':parent['log_id'],
            'rec_model_version':None,'produced_at_utc':WALL+timedelta(seconds=i)})
    return impressions+clicks


class FutureViewTests(unittest.TestCase):
    def setUp(self):self.requests,self.events,self.sessions=future_fixture()
    def calculate(self):return future_view_metrics(self.requests,self.events,self.sessions,as_of=ASOF)

    def test_hand_counted_denominators(self):
        r=self.calculate()['groups'][0]
        self.assertEqual((r['hit_requests'],r['eligible_requests'],r['requests_with_future_view']),(2,4,3))
        self.assertEqual(r['future_view_hit_rate'],.5)
        self.assertAlmostEqual(r['future_view_hit_rate_given_future_view'],2/3)

    def test_transport_retries_do_not_change_metrics(self):
        expected=self.calculate()['groups']
        self.requests+=copy.deepcopy(self.requests);self.events+=copy.deepcopy(self.events)
        self.sessions+=copy.deepcopy(self.sessions)
        r=self.calculate();self.assertEqual(r['groups'],expected)
        self.assertEqual((r['duplicate_requests_removed'],r['duplicate_views_removed'],r['duplicate_sessions_removed']),(4,3,1))

    def test_repeated_view_is_one_request_hit(self):
        self.events.append({**self.events[0],'event_id':'repeat','event_time_utc':START+timedelta(seconds=16)})
        self.assertEqual(self.calculate()['groups'][0]['hit_requests'],2)

    def test_wrong_run_session_user_and_non_replay_do_not_match(self):
        expected=self.calculate()['groups']
        for key,value in [('replay_run_id','other'),('session_id','other'),('user_id','other'),('source','loadtest')]:
            self.events.append({**self.events[0],'event_id':'wrong-'+key,key:value,'product_id':'401',
                                'event_time_utc':START+timedelta(seconds=41)})
        self.assertEqual(self.calculate()['groups'],expected)

    def test_late_open_and_incomplete_sessions_are_excluded(self):
        for extra in ({'has_late':True},{'label_status':'open_at_end'},
                      {'complete_before_utc':self.sessions[0]['last_event_at_utc']+timedelta(minutes=30,seconds=1)}):
            _,_,self.sessions=future_fixture();self.sessions[0].update(extra)
            self.assertEqual(self.calculate()['groups'],[])

    def test_non_view_and_rejected_events_are_excluded(self):
        expected=self.calculate()['groups']
        for i,extra in enumerate([{'event_type':'purchase'},{'judge_result':'late'},{'judge_result':'duplicate'}]):
            self.events.append({**self.events[0],'event_id':f'exclude-{i}','product_id':'401',
                                'event_time_utc':START+timedelta(seconds=41),**extra})
        self.assertEqual(self.calculate()['groups'],expected)

    def test_same_second_source_row_controls_future_order(self):
        event={**self.events[0],'event_id':'tie','product_id':'401','event_time_utc':self.requests[-1]['requested_at'],'source_row':41}
        self.events.append(event)
        self.assertEqual(self.calculate()['groups'][0]['hit_requests'],3)
        event['source_row']=40
        self.assertEqual(self.calculate()['groups'][0]['hit_requests'],2)

    def test_same_time_without_order_is_not_a_false_miss(self):
        self.events.append({**self.events[0],'event_id':'tie','event_time_utc':self.requests[-1]['requested_at']})
        del self.requests[-1]['source_row']
        r=self.calculate();self.assertEqual(r['groups'][0]['eligible_requests'],3)
        self.assertEqual(r['ignored_requests']['ambiguous_same_time_order'],1)

    def test_completed_boundary_excludes_future_data(self):
        self.assertEqual(future_view_metrics(self.requests,self.events,self.sessions,as_of=START+timedelta(seconds=30))['groups'],[])

    def test_conflicting_identity_is_rejected(self):
        self.events.append({**self.events[0],'product_id':'different'})
        with self.assertRaises(ValueError):self.calculate()

    def test_top_k_only_uses_final_recommendation_order(self):
        r=future_view_metrics(self.requests,self.events,self.sessions,as_of=ASOF,top_k=1)
        self.assertEqual(r['groups'][0]['hit_requests'],2)
        self.requests[0]['ranked_product_ids'].reverse()
        r=future_view_metrics(self.requests,self.events,self.sessions,as_of=ASOF,top_k=1)
        self.assertEqual(r['groups'][0]['hit_requests'],1)

    def test_no_requests_is_unmeasured(self):
        r=future_view_metrics([],[],[],as_of=ASOF)
        self.assertEqual(r['status'],'no_eligible_requests');self.assertFalse(r['groups'])

    def test_model_fallback_and_purpose_are_separate(self):
        self.requests[0].update(is_fallback=True,request_purpose='home_popular')
        self.requests[1]['rec_model_version']='other-model'
        self.assertEqual(len(self.calculate()['groups']),3)

    def test_no_future_view_contributes_zero_in_primary(self):
        r=future_view_metrics([self.requests[-1]],self.events,self.sessions,as_of=ASOF)['groups'][0]
        self.assertEqual(r['future_view_hit_rate'],0.)
        self.assertIsNone(r['future_view_hit_rate_given_future_view'])

    def test_future_view_belongs_to_original_request_window(self):
        request={**self.requests[0],'requested_at':START+timedelta(minutes=59,seconds=55)}
        event={**self.events[0],'event_time_utc':START+timedelta(hours=1,seconds=5)}
        self.sessions[0]['last_event_at_utc']=START+timedelta(hours=1,seconds=6)
        r=future_view_metrics([request],[event],self.sessions,as_of=ASOF)['groups'][0]
        self.assertEqual(r['hit_requests'],1)
        self.assertEqual(r['window_start'],START.isoformat())

    def test_stale_session_snapshot_is_not_scored(self):
        self.events.append({**self.events[0],'event_id':'inconsistent','product_id':'401',
                            'event_time_utc':START+timedelta(seconds=41)})
        r=self.calculate()
        self.assertFalse(r['groups']);self.assertEqual(r['ignored_requests']['session_snapshot_mismatch'],4)


class DemoCtrTests(unittest.TestCase):
    def setUp(self):self.logs=demo_fixture()
    def calculate(self):return demo_ctr(self.logs,as_of=ASOF)

    def test_hand_counted_item_and_request_rates(self):
        r=self.calculate()['groups'][0]
        self.assertEqual((r['clicked_item_impressions'],r['unique_item_impressions']),(3,5))
        self.assertEqual(r['item_impression_ctr'],.6)
        self.assertEqual(r['request_click_rate'],1.)

    def test_repeated_clicks_and_transport_retries_are_not_extra_successes(self):
        self.logs.append({**self.logs[5],'log_id':'another-click'})
        self.logs+=copy.deepcopy(self.logs)
        r=self.calculate()['groups'][0]
        self.assertEqual(r['item_impression_ctr'],.6)
        self.assertEqual(r['valid_unique_click_logs'],4)

    def test_wrong_browser_request_product_position_are_not_linked(self):
        parent=self.logs[2]
        valid={**parent,'log_type':'click','log_id':'valid-new-click','impression_id':'i3',
               'rec_model_version':None,'produced_at_utc':WALL+timedelta(seconds=10)}
        for key,value in [('raw_session_id','other'),('request_id','other'),('product_id','wrong'),('position',99)]:
            self.logs.append({**valid,'log_id':'bad-'+key,key:value})
        self.assertEqual(self.calculate()['groups'][0]['item_impression_ctr'],.6)

    def test_no_cross_run_or_source_join(self):
        self.logs.append({**self.logs[-1],'log_id':'wrong-run','replay_run_id':'other'})
        self.logs.append({**self.logs[-1],'log_id':'wrong-source','source':'human_demo','replay_run_id':'r'})
        self.assertEqual(self.calculate()['groups'][0]['item_impression_ctr'],.6)

    def test_loadtest_is_not_demo_ctr(self):
        self.logs+=[{**row,'source':'loadtest'} for row in self.logs]
        self.assertEqual(self.calculate()['groups'][0]['unique_item_impressions'],5)

    def test_paused_replay_uses_parent_link_and_wall_times(self):
        self.assertTrue(all(row['replay_time_utc']==START for row in self.logs))
        self.assertEqual(self.calculate()['groups'][0]['clicked_item_impressions'],3)

    def test_click_before_exposure_is_excluded(self):
        self.logs[-1]['produced_at_utc']=WALL-timedelta(seconds=1)
        self.assertEqual(self.calculate()['groups'][0]['clicked_item_impressions'],2)

    def test_click_model_is_optional_but_conflicting_model_is_not_linked(self):
        self.assertEqual(self.calculate()['groups'][0]['clicked_item_impressions'],3)
        self.logs[-1]['rec_model_version']='different'
        self.assertEqual(self.calculate()['groups'][0]['clicked_item_impressions'],2)

    def test_cross_window_click_stays_with_exposure_cohort(self):
        self.logs[-1]['replay_time_utc']=START+timedelta(hours=1)
        r=self.calculate()['groups'];self.assertEqual(len(r),1)
        self.assertEqual(r[0]['clicked_item_impressions'],3)

    def test_null_live_run_is_supported(self):
        for row in self.logs:row['replay_run_id']=None
        self.assertEqual(self.calculate()['groups'][0]['item_impression_ctr'],.6)

    def test_conflicting_log_id_fails(self):
        self.logs.append({**self.logs[0],'position':100})
        with self.assertRaises(ValueError):self.calculate()

    def test_zero_denominator_is_unmeasured(self):
        r=demo_ctr([],as_of=ASOF)
        self.assertEqual(r['status'],'no_eligible_impressions');self.assertFalse(r['groups'])


if __name__=='__main__':unittest.main()
