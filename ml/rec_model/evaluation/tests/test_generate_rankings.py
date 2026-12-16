"""Two-mode generation uses one candidate matrix and never fits a model."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from reco.core import FEATURES, Event, timestamp
from reco.team_replay import load_policy
from ml.rec_model.lineage import input_code_receipt
from ml.rec_model.price_policy import PriceState, PRICE_POLICY
from ml.rec_model.evaluation import generate_rankings as generator, ranking_modes


class FixedScores:
    def predict(self, features, **kwargs):
        return features[:, FEATURES.index('cf_score')]


class GenerateRankingsTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.frozen=self.root/'frozen'; self.frozen.mkdir()
        self.model=self.root/'model'; self.model.mkdir()
        self.database=self.root/'events.sqlite'
        self.relations=self.root/'relations.json'; self.relations.write_text('{}')
        self.batches=self.root/'batches.json'
        self.policy=load_policy()
        self.start=timestamp('2019-11-01T00:00:00Z')
        self.requests=[{'request_id':'q1','user':'9','session_id':'q1','request_time_utc':'2019-11-01T02:00:00Z',
                        'confirmed_at_utc':'2019-11-01T03:00:01Z','eligible_purchase_ids':['20']}]
        self.write_json(self.batches,[{'cutoff':self.start,'available_at':self.start}])
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute('CREATE TABLE events (event_id TEXT,ts INTEGER,row_no INTEGER,source TEXT,user_id INTEGER,item_id INTEGER,action INTEGER,category TEXT,brand TEXT,price REAL,raw_session TEXT)')
            connection.executemany('INSERT INTO events VALUES (?,?,?,?,?,?,?,?,?,?,?)',[
                ('bg1',self.start-100,1,'fixture',99,10,2,'phone','brand',0.,''),
                ('bg2',self.start-90,2,'fixture',99,20,2,'phone','brand',10.,''),
                ('bg3',self.start-80,3,'fixture',99,30,2,'phone','brand',20.,''),
                ('q1',self.start+7200,4,'fixture',9,100,0,'phone','brand',20.,''),
                ('purchase',self.start+7300,5,'fixture',9,20,2,'phone','brand',10.,'')])
        sample={'version':'fixture-only','basis_points':200,'users':2,'user_list_sha256':'a'*64}
        self.write_json(self.database.with_suffix('.manifest.json'),{'complete':True,'event_db_sha256':generator.digest(self.database),
                                                                  'common_sample':sample})
        self.write_rows()
        self.manifest={'period_utc':['2019-11-01T00:00:00Z','2019-11-03T00:00:00Z'],
                       'sources':{'sample':sample['version'],'user_list_sha256':sample['user_list_sha256'],
                                  'index_sha256':generator.digest(self.database)},
                       'requests_sha256':generator.digest(self.frozen/'requests.jsonl'),
                       'counts':{'requests':1,'users':1,'with_truth':1,'without_truth':0,'users_with_truth':1},
                       'relations':{'retriever_version':'fixture-cf','source_json_sha256':generator.digest(self.relations),
                                    'data_cutoff_at':'2019-11-01T00:00:00Z'},
                       'thresholds':{'maximum_recall_drop':.01,'ndcg_ci_floor_exclusive':0}}
        self.write_json(self.frozen/'manifest.json',self.manifest)
        (self.model/'ranker.txt').write_text('test-only: prediction is explicitly patched with fixed scores')
        self.write_json(self.model/'policy.json',self.policy)
        self.write_json(self.model/'request-samples.json',{})
        self.report={**input_code_receipt(),'training_executed':True,'serving_loader_accepts_input_version':True,
                     'bundle_scope':'team_candidate','features':FEATURES,'feature_dtype':'float32','price_policy':PRICE_POLICY,
                     'policy':self.policy,'training_code':{'git_commit':'b'*40},'code_version':'b'*40,
                     'training_input':{'team_sample':sample},'validation_end_utc':'2019-11-01T00:00:00Z',
                     'checksums':{name:generator.digest(self.model/name) for name in ('ranker.txt','policy.json','request-samples.json')}}
        self.report.update(windows={'rank_train':['2019-10-08','2019-10-25'], 'validation':['2019-10-25','2019-11-01']},
                           label_cutoff_at='2019-10-25T00:00:00Z',
                           requests={'rank_train':{'last_raw_session_event_for_rankable_groups_utc':'2019-10-24T22:00:00Z'}})
        self.report['policy'].update(session_gap_seconds=1800, session_gap_boundary='over')
        self.write_json(self.model/'price-model.json',self.report)
        self.output=self.root/'rankings'

    def write_json(self,path,value):
        path.write_text(json.dumps(value),encoding='utf-8')

    def write_rows(self):
        (self.frozen/'requests.jsonl').write_text(''.join(json.dumps(row)+'\n' for row in self.requests),encoding='utf-8')

    def generate(self):
        with patch.object(generator,'load_team_ranker',return_value=(self.policy,FixedScores(),self.report)):
            return generator.generate(self.frozen,self.model,self.database,self.relations,self.batches,self.output)

    def test_actual_candidate_reconstruction_generates_same_inputs_for_both_rankings(self):
        before={p:generator.digest(p) for p in (self.database,self.batches,self.relations)}
        proof=self.generate()
        rules=list(ranking_modes.rows(self.output/'rules.jsonl'))
        hybrid=list(ranking_modes.rows(self.output/'hybrid.jsonl'))
        self.assertEqual(rules[0]['candidate_ids'],['10','20','30'])
        self.assertEqual(rules[0]['candidate_ids'],hybrid[0]['candidate_ids'])
        self.assertEqual(rules[0]['input_sha256'],hybrid[0]['input_sha256'])
        self.assertEqual(rules[0]['eligible_purchase_ids'],['20'])
        self.assertEqual(rules[0]['request_time_utc'],self.requests[0]['request_time_utc'])
        self.assertFalse(proof['training_executed'])
        self.assertEqual(proof['team_api_validation'],'unverified')
        self.assertEqual(before,{p:generator.digest(p) for p in before})
        result=ranking_modes.compare(self.frozen,self.output/'rules.jsonl',self.output/'hybrid.jsonl',
                                     self.output/'comparison-evidence.json',self.model,10,42,
                                     events=self.database,relations=self.relations,interest_batches=self.batches)
        self.assertEqual(result['T-RET-05']['reason'],'insufficient_requests')
        with self.assertRaises(FileExistsError):self.generate()

    def test_identical_candidates_can_have_distinct_rankings_without_feature_changes(self):
        state=PriceState(self.policy)
        event=Event('q',self.start+1,0,'fixture',9,100,0,'phone','brand',10.,'')
        state.observe(event)
        for item in (10,20,30):state.metadata[item]={'category':'phone','brand':'brand','price':10.}
        features=np.zeros((3,18),dtype=np.float32)
        features[:,FEATURES.index('last_item_gap_log')]=-1
        features[:,FEATURES.index('cf_score')]=[1,3,2]
        query={'items':[10,20,30],'features':features}
        left,right=generator.ranking_pair(query,state,event,FixedScores(),self.requests[0],'fixture-cf')
        self.assertEqual(left['ranked_ids'],['10','20','30'])
        self.assertEqual(right['ranked_ids'],['20','30','10'])
        self.assertEqual(left['input_sha256'],right['input_sha256'])
        np.testing.assert_array_equal(features,query['features'])

    def test_changed_session_or_source_blocks_generation_without_output(self):
        self.requests[0]['session_id']='other'
        self.write_rows();self.manifest['requests_sha256']=generator.digest(self.frozen/'requests.jsonl')
        self.write_json(self.frozen/'manifest.json',self.manifest)
        with self.assertRaisesRegex(ValueError,'Request context differs'):self.generate()
        self.assertFalse(self.output.exists())
        self.requests[0]['session_id']='q1';self.write_rows()
        self.manifest['requests_sha256']=generator.digest(self.frozen/'requests.jsonl')
        self.manifest['sources']['index_sha256']='f'*64
        self.write_json(self.frozen/'manifest.json',self.manifest)
        with self.assertRaisesRegex(ValueError,'index differs'):self.generate()
        self.assertFalse(self.output.exists())

    def test_wrong_relation_or_missing_batch_is_rejected(self):
        self.relations.write_text('{"10":[]}')
        with self.assertRaisesRegex(ValueError,'relation source differs'):self.generate()
        self.relations.write_text('{}')
        self.batches.write_text('[]')
        with self.assertRaisesRegex(ValueError,'batch history'):self.generate()
        self.assertFalse(self.output.exists())

    def test_source_mutation_during_ranking_leaves_no_completed_output(self):
        original=generator.ranking_pair
        def mutate(*args,**kwargs):
            result=original(*args,**kwargs)
            self.relations.write_text('{"changed":[]}')
            return result
        with patch.object(generator,'ranking_pair',side_effect=mutate):
            with self.assertRaisesRegex(ValueError,'changed during generation'):self.generate()
        self.assertFalse(self.output.exists())

    def test_invalid_candidate_matrix_fails_before_scoring(self):
        state=PriceState(self.policy)
        event=Event('q',self.start+1,0,'fixture',9,100,0,'phone','brand',10.,'')
        for invalid in (np.zeros((1,18),dtype=np.float64),np.full((1,18),np.nan,dtype=np.float32)):
            with self.assertRaisesRegex(ValueError,'candidate inputs'):
                generator.ranking_pair({'items':[1],'features':invalid},state,event,FixedScores(),self.requests[0],'fixture-cf')


if __name__=='__main__':unittest.main()
