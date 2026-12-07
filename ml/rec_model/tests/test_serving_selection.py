"""Selection uses frozen evaluation evidence and the existing team ranking paths."""
from copy import deepcopy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import numpy as np
from reco.core import FEATURES, Event, timestamp
from reco.team_replay import load_policy
from ml.rec_model.candidates.team_prior_interest import TeamPriorInterest
from ml.rec_model.data_prep.team_sessions import iter_team_events
from ml.rec_model.evaluation.ranking_modes import decision
from ml.rec_model.inference import rank_team_request
from ml.rec_model.price_policy import PriceState
from ml.rec_model import serving_selection as selection


class ServingSelectionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.model = self.root/'model'
        self.model.mkdir()
        self.policy = load_policy()
        for name, data in [('ranker.txt', b'unit-test fixture; no training'),
                           ('policy.json', json.dumps(self.policy).encode()),
                           ('price-model.json', b'{}'), ('request-samples.json', b'{}')]:
            (self.model/name).write_bytes(data)
        self.targets = Path(selection.__file__).resolve().parents[1]/'retraining/targets.json'
        self.settings = json.loads(self.targets.read_bytes())
        self.report = {'scope':'offline_development_ranking_comparison',
            'ranking_modes':{'rules':selection.RULES,'hybrid':selection.HYBRID},
            'counts':{'with_truth':100,'users_with_truth':2},
            'comparisons':{
                'ndcg':{'unit':'user','users':2,'mean_delta':.01,'ci95':[-.01,.03]},
                'recall':{'unit':'user','users':2,'mean_delta':.01,'ci95':[-.01,.03]}},
            'evidence':{'targets_sha256':selection.digest(self.targets),
                'relations':{'retriever_version':'fixture-cf'},'input_code_version':'a'*64,
                'code_version':'b'*40,'validation_end_utc':'2019-11-01T00:00:00Z'}}
        for name, field in [('ranker.txt','model_sha256'),('policy.json','policy_sha256'),
                            ('price-model.json','training_report_sha256'),('request-samples.json','training_requests_sha256')]:
            self.report['evidence'][field] = selection.digest(self.model/name)
        self.path = self.root/'comparison.json'
        self.refresh()
        self.loader = self.enterContext(patch('ml.rec_model.lineage.load_team_ranker',
            return_value=(self.policy, Mock(), {'input_code_version':'a'*64,'code_version':'b'*40})))

    def refresh(self):
        self.report['T-RET-05'] = decision(self.report['comparisons']['ndcg'], self.report['comparisons']['recall'],
            self.settings['T-RET-05'], purchase_requests=self.report['counts']['with_truth'],
            minimum_requests=self.settings['T-RET-02']['rec_purchase_requests'])
        self.path.write_bytes((json.dumps(self.report)+'\n').encode())

    def prepare(self):
        return selection.prepare_selection(self.path, selection.digest(self.path), self.model)

    def resolve(self, value, **changes):
        args = {'model_sha256':selection.digest(self.model/'ranker.txt'),
                'policy_sha256':selection.digest(self.model/'policy.json'), 'retriever_version':'fixture-cf'}
        return selection.selected_mode(value, self.policy, **{**args, **changes})

    def context(self, candidate_count=3):
        policy = {**self.policy, 'direct_items':0}
        state = PriceState(policy)
        at = timestamp('2019-11-02T01:00:00Z')
        events = list(iter_team_events([(Event('request',at,1,'fixture',9,100,0,'phone','brand',10.,'raw'), 'session')]))
        event = events[0]
        state.observe(event)
        for item in range(1,candidate_count+1):
            state.metadata[item] = {'category':'phone','brand':'brand','price':10.}
            state.popularity[item] = item
        reader = Mock(version='fixture-cf')
        reader.get_many.return_value = {100:[]}
        inputs = {'current_events':events,'prior_interest':TeamPriorInterest(event.event_id,event.user,event.session,event.ts,{}),
                  'user_purchases':(), 'browser_purchases':()}
        return state,event,reader,inputs

    def ranked(self, value, *, candidates=3):
        state,event,reader,inputs = self.context(candidates)
        booster = Mock()
        # Pure ranking fixture; candidate IDs/order/features still use real candidate code.
        scorer = self.enterContext(patch('ml.rec_model.inference.hybrid_replay.score_hybrid',
            side_effect=lambda _, q: np.arange(len(q['items']),dtype=float)))
        result = selection.rank_selected_team_request(value,state,event,reader,
            model_sha256=value['model_sha256'],policy_sha256=value['policy_sha256'],
            rec_model_version='fixture-rec',ranker_version='a'*64,booster=booster,**inputs)
        return result,scorer,reader

    def test_keep_rules_routes_to_real_rules_and_never_scores_model(self):
        value=self.prepare()
        result,scorer,_=self.ranked(value)
        self.assertEqual(result['ranking_mode'],selection.RULES)
        self.assertEqual(result['rec_model_version'],'fixture-rec')
        self.assertEqual(result['retriever_version'],'fixture-cf')
        self.assertIsNone(result['ranker_version'])
        self.assertEqual(result['candidate_count'],3)
        self.assertEqual(result['feature_count'],18)
        self.assertEqual(len(result['items']),3)
        self.assertTrue(all(item['reason'] for item in result['items']))
        scorer.assert_not_called()
        state,event,reader,inputs=self.context()
        expected=rank_team_request(state,event,reader,mode='rules',rec_model_version='fixture-rec',**inputs)
        self.assertEqual(result,expected)

    def test_positive_comparison_selects_hybrid_and_scores_only_then(self):
        self.report['comparisons']['ndcg']['ci95']=[.001,.03]
        self.refresh()
        value=self.prepare()
        self.assertEqual(self.resolve(value),'hybrid')
        result,scorer,_=self.ranked(value)
        self.assertEqual(result['ranking_mode'],selection.HYBRID)
        self.assertEqual(result['ranker_version'],'a'*64)
        scorer.assert_called_once()
        rules=deepcopy(value)
        rules.update(decision='keep_rules',mode='rules',ranking_mode=selection.RULES)
        baseline,_,_=self.ranked(rules)
        self.assertNotEqual([r['item_id'] for r in baseline['items']],[r['item_id'] for r in result['items']])

    def test_minimum_99_100_101_uses_existing_T_RET_05_gate(self):
        self.report['comparisons']['ndcg']['ci95']=[.001,.03]
        for count,expected in [(99,'rules'),(100,'hybrid'),(101,'hybrid')]:
            with self.subTest(count=count):
                self.report['counts']['with_truth']=count
                self.refresh()
                self.assertEqual(self.prepare()['mode'],expected)

    def test_short_and_long_candidate_pools_keep_actual_counts_and_top_ten(self):
        for count in (1,3,12):
            with self.subTest(count=count):
                result,_,_=self.ranked(self.prepare(),candidates=count)
                self.assertEqual(result['candidate_count'],count)
                self.assertEqual(len(result['items']),min(10,count))

    def test_wrong_model_policy_or_relation_is_rejected_before_candidate_read(self):
        value=self.prepare()
        for key in ('model_sha256','policy_sha256','retriever_version'):
            with self.subTest(key=key),self.assertRaises(ValueError):
                self.resolve(value,**{key:'wrong' if key=='retriever_version' else 'f'*64})
        state,event,reader,inputs=self.context()
        with self.assertRaises(ValueError):
            selection.rank_selected_team_request(value,state,event,reader,model_sha256='f'*64,
                policy_sha256=value['policy_sha256'],rec_model_version='fixture-rec',**inputs)
        reader.get_many.assert_not_called()

    def test_caller_cannot_override_selected_rules(self):
        value=self.prepare();state,event,reader,inputs=self.context()
        with self.assertRaisesRegex(ValueError,'cannot override'):
            selection.rank_selected_team_request(value,state,event,reader,model_sha256=value['model_sha256'],
                policy_sha256=value['policy_sha256'],rec_model_version='fixture-rec',mode='hybrid',**inputs)
        reader.get_many.assert_not_called()

    def test_tampered_or_missing_selection_is_rejected(self):
        value=self.prepare()
        for key,replacement in [('decision','unknown'),('mode','hybrid'),('ranking_mode',selection.HYBRID),('comparison_sha256','bad')]:
            with self.subTest(key=key),self.assertRaises(ValueError):
                self.resolve({**value,key:replacement})
        with self.assertRaises(ValueError):self.resolve({})
        with self.assertRaises(ValueError):self.resolve(None)

    def test_selection_checksum_and_training_policy_are_preserved(self):
        before={p:selection.digest(p) for p in self.model.iterdir()}
        value=self.prepare();path=self.root/'selection.json'
        path.write_bytes(json.dumps(value).encode())
        self.assertEqual(selection.read_selection(path,selection.digest(path)),value)
        with self.assertRaises(ValueError):selection.read_selection(path,'f'*64)
        path.write_bytes(b'[]')
        with self.assertRaisesRegex(ValueError,'selection object'):
            selection.read_selection(path,selection.digest(path))
        self.assertEqual(before,{p:selection.digest(p) for p in self.model.iterdir()})

    def test_changed_report_or_training_artifact_is_rejected(self):
        with self.assertRaisesRegex(ValueError,'Comparison checksum'):
            selection.prepare_selection(self.path,'f'*64,self.model)
        for name in ('ranker.txt','policy.json','price-model.json','request-samples.json'):
            with self.subTest(name=name):
                path=self.model/name;original=path.read_bytes();path.write_bytes(original+b' ')
                with self.assertRaises(ValueError):self.prepare()
                path.write_bytes(original)

    def test_forged_decision_or_nonfinite_metrics_fail(self):
        self.report['T-RET-05']['decision']='recommend_hybrid'
        self.path.write_bytes(json.dumps(self.report).encode())
        with self.assertRaisesRegex(ValueError,'decision differs'):self.prepare()
        self.refresh();self.report['comparisons']['ndcg']['ci95'][0]=float('nan')
        self.path.write_bytes(json.dumps(self.report).encode())
        with self.assertRaisesRegex(ValueError,'Nonfinite'):self.prepare()

    def test_wrong_threshold_or_training_code_is_rejected(self):
        for key in ('targets_sha256','input_code_version','code_version'):
            with self.subTest(key=key):
                original=self.report['evidence'][key];self.report['evidence'][key]='f'*64
                self.refresh()
                with self.assertRaises(ValueError):self.prepare()
                self.report['evidence'][key]=original
        self.refresh()


if __name__ == '__main__':
    unittest.main()
