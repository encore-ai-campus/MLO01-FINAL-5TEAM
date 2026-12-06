from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from reco.core import FEATURES
from ml.rec_model.evaluation import ranking_modes as ranking
from ml.rec_model.price_policy import PRICE_POLICY
from ml.rec_model.lineage import input_code_receipt


class RankingModeTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix='220-ranking-test-')))
        self.frozen = self.root / 'frozen'
        self.model = self.root / 'model'
        self.frozen.mkdir()
        self.model.mkdir()
        self.rules, self.hybrid, self.evidence = [self.root / name for name in ('rules.jsonl', 'hybrid.jsonl', 'evidence.json')]
        self.requests = [
            {'request_id': f'q{i}', 'user': f'u{i}', 'request_time_utc': f'2019-11-01T0{i + 1}:00:00Z',
             'confirmed_at_utc': '2019-11-01T05:00:00Z', 'eligible_purchase_ids': ['a'] if i < 2 else []}
            for i in range(3)
        ]
        self.manifest = {'period_utc': ['2019-11-01T00:00:00Z', '2019-11-03T00:00:00Z'],
                         'sources': {'sample': 'synthetic-test-only', 'user_list_sha256': 'c' * 64}, 'counts': {},
                         'relations': {'retriever_version': 'cf-fixture', 'source_json_sha256': 'b' * 64,
                                       'data_cutoff_at': '2019-11-01T00:00:00Z'},
                         'thresholds': {'maximum_recall_drop': .01, 'ndcg_ci_floor_exclusive': 0}}
        self.left = [{**row, 'candidate_ids': ['a', 'b', 'c'], 'ranked_ids': ['b', 'a', 'c'],
                      'retriever_version': 'cf-fixture', 'ranking_mode': ranking.RULES, 'input_sha256':'d'*64} for row in self.requests]
        self.right = [{**row, 'ranked_ids': ['a', 'b', 'c'], 'ranking_mode': ranking.HYBRID} for row in self.left]
        (self.model / 'ranker.txt').write_text('Synthetic checksum fixture only; no trained model or model prediction.\n')
        (self.model / 'policy.json').write_text('{"synthetic_test_only":true}\n')
        (self.model / 'request-samples.json').write_text('{}\n')
        self.report = {'training_executed': True, 'bundle_scope': 'team_candidate', 'feature_dtype':'float32',
                       'training_code': {'git_commit':'a'*40}, 'policy':{'synthetic_test_only':True}, 'features': FEATURES,
                       'price_policy': PRICE_POLICY, 'input_route': 'team', 'input_version_scheme': 'team-candidate-inputs-v1',
                       **input_code_receipt(), 'serving_loader_accepts_input_version': True,
                       'code_version': 'a' * 40, 'checksums': {name: ranking.digest(self.model / name)
                       for name in ('ranker.txt', 'policy.json','request-samples.json')}, 'validation_end_utc': '2019-11-01T00:00:00Z',
                       'training_input': {'team_sample': {'basis_points':200, 'version': 'synthetic-test-only', 'user_list_sha256': 'c' * 64}}}
        self.report.update(windows={'rank_train':['2019-10-08','2019-10-25'], 'validation':['2019-10-25','2019-11-01']},
                           label_cutoff_at='2019-10-25T00:00:00Z',
                           requests={'rank_train':{'last_raw_session_event_for_rankable_groups_utc':'2019-10-24T22:00:00Z'}})
        self.report['policy'].update(session_gap_seconds=1800, session_gap_boundary='over')
        self.write_json(self.model / 'policy.json', self.report['policy'])
        self.report['checksums']['policy.json'] = ranking.digest(self.model / 'policy.json')
        self.write_all()

    def write_json(self, path, value):
        path.write_text(json.dumps(value) + '\n', encoding='utf-8')

    def write_rows(self, path, values):
        path.write_text(''.join(json.dumps(value) + '\n' for value in values), encoding='utf-8')

    def write_all(self):
        self.write_rows(self.frozen / 'requests.jsonl', self.requests)
        self.manifest['requests_sha256'] = ranking.digest(self.frozen / 'requests.jsonl')
        truth = [r for r in self.requests if r['eligible_purchase_ids']]
        self.manifest['counts'] = {'requests': len(self.requests), 'users': len({r['user'] for r in self.requests}),
                                   'with_truth': len(truth), 'without_truth': len(self.requests) - len(truth),
                                   'users_with_truth': len({r['user'] for r in truth})}
        self.write_json(self.frozen / 'manifest.json', self.manifest)
        self.write_json(self.model / 'price-model.json', self.report)
        self.write_rows(self.rules, self.left)
        self.write_rows(self.hybrid, self.right)
        self.refresh_evidence()

    def refresh_evidence(self):
        self.write_json(self.evidence, {
            'frozen_manifest_sha256': ranking.digest(self.frozen / 'manifest.json'),
            'requests_sha256': self.manifest['requests_sha256'], 'rules_sha256': ranking.digest(self.rules),
            'hybrid_sha256': ranking.digest(self.hybrid), 'training_report_sha256': ranking.digest(self.model / 'price-model.json'),
            'model_sha256': ranking.digest(self.model / 'ranker.txt'), 'policy_sha256': ranking.digest(self.model / 'policy.json'),
            'training_requests_sha256':ranking.digest(self.model/'request-samples.json'),
            'relations': self.manifest['relations'], 'input_code_version': self.report.get('input_code_version'),
            'code_version': self.report.get('code_version'),
        })

    def compare(self):
        return ranking.compare(self.frozen, self.rules, self.hybrid, self.evidence, self.model, 40, 42)

    def test_same_candidates_reordered_rankings_produce_two_metrics_and_user_ci(self):
        result = self.compare()
        self.assertEqual(result['counts']['requests'], 3)
        self.assertEqual(result['comparisons']['ndcg']['users'], 2)
        self.assertEqual([m['metric'] for m in result['metrics']], ['NDCG@10', 'Recall@10'])
        self.assertAlmostEqual(result['metrics'][0]['rules'], 1 / ranking.math.log2(3))
        self.assertEqual(result['metrics'][0]['hybrid'], 1)
        self.assertEqual(result['metrics'][1]['hybrid_minus_rules'], 0)
        self.assertEqual(result['T-RET-05']['decision'], 'recommend_hybrid')
        self.assertFalse(result['T-RET-05']['deployment_changed'])
        self.assertEqual(result['team_api_validation'], 'unverified')

    def test_tret05_strict_ci_floor_and_inclusive_recall_boundary(self):
        target = self.manifest['thresholds']
        for low, delta, expected in ((0, 0, 'keep_rules'), (.001, -.01, 'recommend_hybrid'),
                                     (.001, -.010000000000000009, 'recommend_hybrid'),
                                     (.001, -.010001, 'keep_rules'), (-.001, .1, 'keep_rules'),
                                     (None, None, 'keep_rules')):
            with self.subTest(low=low, delta=delta):
                self.assertEqual(ranking.decision({'ci95': [low, .1]}, {'mean_delta': delta}, target)['decision'], expected)

    def test_identical_rankings_keep_rules(self):
        for row in self.right:
            row['ranked_ids'] = ['b', 'a', 'c']
        self.write_all()
        result = self.compare()
        self.assertEqual(result['comparisons']['ndcg']['ci95'], [0, 0])
        self.assertEqual(result['T-RET-05']['decision'], 'keep_rules')

    def test_one_truth_user_or_no_truth_keeps_rules(self):
        for rowset in (self.requests, self.left, self.right):
            rowset[1]['user'] = 'u0'
        self.write_all()
        result = self.compare()
        self.assertEqual(result['T-RET-05']['reason'], 'insufficient_users')
        self.assertEqual(result['comparisons']['ndcg']['ci95'], [None, None])
        for rowset in (self.requests, self.left, self.right):
            for row in rowset:
                row['eligible_purchase_ids'] = []
        self.write_all()
        result = self.compare()
        self.assertEqual(result['T-RET-05']['decision'], 'keep_rules')
        self.assertIsNone(result['metrics'][0]['rules'])

    def test_pair_rejects_request_user_truth_candidates_ranking_and_relation_mismatch(self):
        original = deepcopy(self.right)
        cases = [('request_id', 'different'), ('user', 'different'), ('eligible_purchase_ids', ['c']),
                 ('candidate_ids', ['b', 'a', 'c']), ('candidate_ids', ['a', 'b']),
                 ('candidate_ids', ['a', 'a', 'c']), ('candidate_ids', [1, 'b', 'c']),
                 ('ranked_ids', ['a']), ('ranked_ids', ['a', 'b', 'outside']),
                 ('ranked_ids', ['a', 'a', 'b']), ('ranking_mode', ranking.RULES),
                 ('retriever_version', 'other'), ('input_sha256','bad'), ('input_sha256','e'*64)]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                self.right = deepcopy(original)
                self.right[0][key] = value
                self.write_all()
                with self.assertRaises(ValueError):
                    self.compare()

    def test_pair_rejects_missing_extra_and_duplicate_request_rows(self):
        original = deepcopy(self.right)
        for altered in (original[:-1], original + original[:1], [original[0], original[0], original[2]]):
            with self.subTest(rows=len(altered)):
                self.right = altered
                self.write_all()
                with self.assertRaises(ValueError):
                    self.compare()

    def test_frozen_hash_duplicate_count_and_period_are_checked(self):
        path = self.frozen / 'requests.jsonl'
        path.write_text(path.read_text() + '\n')
        with self.assertRaisesRegex(ValueError, 'content changed'):
            ranking.read_frozen(self.frozen)
        self.requests[1]['request_id'] = self.requests[0]['request_id']
        self.write_all()
        with self.assertRaisesRegex(ValueError, 'duplicate frozen'):
            ranking.read_frozen(self.frozen)
        self.requests[1]['request_id'] = 'q1'
        for field, value in [('request_time_utc', '2019-11-01T00:00:00Z'),
                             ('confirmed_at_utc', '2019-11-03T00:00:00Z')]:
            before = self.requests[0][field]
            self.requests[0][field] = value
            self.write_all()
            with self.assertRaisesRegex(ValueError, 'outside the frozen period'):
                ranking.read_frozen(self.frozen)
            self.requests[0][field] = before
        self.write_all()
        self.manifest['counts']['requests'] = 100
        self.write_json(self.frozen / 'manifest.json', self.manifest)
        with self.assertRaisesRegex(ValueError, 'counts changed'):
            ranking.read_frozen(self.frozen)

    def test_absent_or_incompatible_177_lineage_blocks_scoring(self):
        original = deepcopy(self.report)
        for key, value in [('input_code_version', None), ('input_code_version', 'f' * 64),
                           ('input_route', 'offline'), ('training_executed', False),
                           ('serving_loader_accepts_input_version', False), ('code_version', None),
                           ('validation_end_utc', '2019-11-02T00:00:00Z')]:
            with self.subTest(key=key):
                self.report = {**original, key: value}
                self.write_all()
                with self.assertRaises(ValueError):
                    self.compare()

    def test_model_policy_and_pair_evidence_cannot_be_substituted(self):
        for path in (self.model / 'ranker.txt', self.model / 'policy.json', self.rules, self.hybrid):
            before = path.read_bytes()
            path.write_bytes(before + b' ')
            with self.subTest(path=path.name), self.assertRaisesRegex(ValueError, 'checksum mismatch'):
                self.compare()
            path.write_bytes(before)
        self.evidence.unlink()
        with self.assertRaises(FileNotFoundError):
            self.compare()

    def test_changed_thresholds_and_same_sample_version_with_different_roster_are_rejected(self):
        self.manifest['thresholds']['maximum_recall_drop'] = .1
        self.write_all()
        with self.assertRaisesRegex(ValueError, 'current T-RET-05'):
            self.compare()
        self.manifest['thresholds']['maximum_recall_drop'] = .01
        self.report['training_input']['team_sample']['user_list_sha256'] = 'd' * 64
        self.write_all()
        with self.assertRaisesRegex(ValueError, 'Training sample differs'):
            self.compare()

    def test_cli_writes_complete_report_once_and_error_writes_nothing(self):
        output = self.root / 'result.json'
        command = [sys.executable, '-B', '-m', 'ml.rec_model.evaluation.ranking_modes',
                   '--frozen', str(self.frozen), '--rules', str(self.rules), '--hybrid', str(self.hybrid),
                   '--evidence', str(self.evidence), '--model-folder', str(self.model),
                   '--repeats', '10', '--output', str(output)]
        environment = os.environ.copy()
        completed = subprocess.run(command, capture_output=True, text=True, env=environment)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(output.read_text('utf-8'))
        self.assertEqual(result['T-RET-05']['decision'], 'recommend_hybrid')
        first_hash = ranking.digest(output)
        repeated = subprocess.run(command, capture_output=True, text=True, env=environment)
        self.assertNotEqual(repeated.returncode, 0)
        self.assertEqual(ranking.digest(output), first_hash)
        self.report['input_code_version'] = None
        self.write_all()
        failed_path = self.root / 'failed.json'
        failed = subprocess.run(command[:-1] + [str(failed_path)], capture_output=True, text=True, env=environment)
        self.assertNotEqual(failed.returncode, 0)
        self.assertFalse(failed_path.exists())


if __name__ == '__main__':
    unittest.main()
