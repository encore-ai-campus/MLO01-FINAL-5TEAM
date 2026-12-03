"""Offline task 202 receipt checks; no network, model fitting or publication."""
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from ml import october_registration as check
from ml import official_sample as official
from ml.conversion_model.models.logistic.model import MODEL_FORMAT, SCHEMAS


def write(path, record):
    path.write_text(json.dumps(record, indent=2) + '\n', encoding='utf-8')


def source_record():
    files = {'ml/example.py': 'a' * 64}
    return {'git_commit': 'b' * 40, 'files_sha256': files,
            'source_sha256': sha256(json.dumps(files, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}


def fixture(root, recommendation=False):
    folder = root / 'model'; folder.mkdir()
    # Unit-test metadata exercises the official gate; these fixture models are never registered.
    october = {'sha256': official.OCTOBER_SHA256, 'sample_rows': 848343, 'sample_users': 60130}
    sample = {**official.SAMPLE, 'official_user_list_sha256': official.USERS_SHA256,
              'official_user_count': official.SAMPLE['users'], 'october_source': october}
    source = source_record()
    if recommendation:
        from ml.rec_model.lineage import input_code_receipt
        from ml.rec_model.price_policy import PRICE_POLICY
        from reco.core import FEATURES
        (folder / 'ranker.txt').write_bytes(b'fixed fake ranker; decoding is tested in task 177')
        write(folder / 'policy.json', {'seed': 42})
        write(folder / 'request-samples.json', {'rank_train': ['a'], 'validation': ['b']})
        report = {**input_code_receipt(), 'training_code': source, 'code_version': source['git_commit'],
                  'features': FEATURES, 'price_policy': PRICE_POLICY, 'feature_dtype': 'float32',
                  'policy': {'seed': 42}, 'training_executed': True, 'bundle_scope': 'team_candidate',
                  'training_input': {'team_sample': sample, 'october': october,
                      'sample_users_sha256': official.USERS_SHA256,
                      'sample_users_all_months': official.SAMPLE['users'],
                      'sample_manifest_sha256': official.MANIFEST_SHA256,
                      'sample_identity_manifest_sha256': official.IDENTITY_SHA256,
                      'candidate_table': {'sha256': 'd' * 64}, 'team_reconstruction': {
                          'event_db_sha256': 'e' * 64, 'interest_batches_sha256': 'f' * 64},
                      'snapshots': {'2019-10-08T00:00:00Z': '1' * 64}},
                  'requests': {'rank_train': {'last_raw_session_event_for_rankable_groups_utc': '2019-10-24T22:27:27Z'},
                               'validation': {'last_raw_session_event_for_rankable_groups_utc': '2019-10-31T19:50:11Z'}},
                  'early_stopping_window': ['2019-10-25', '2019-11-01'],
                  'validation_end_utc': '2019-11-01T00:00:00Z',
                  'train_cutoff_time_utc': '2019-10-31T19:50:11Z',
                  'checksums': {name: check.digest(folder / name)
                                for name in ('ranker.txt', 'policy.json', 'request-samples.json')}}
        report.update(windows={'rank_train':['2019-10-08','2019-10-25'], 'validation':['2019-10-25','2019-11-01']}, label_cutoff_at='2019-10-25T00:00:00Z')
        report['policy'].update(session_gap_seconds=1800, session_gap_boundary='over')
        write(folder / 'policy.json', report['policy'])
        report['checksums']['policy.json'] = check.digest(folder / 'policy.json')
        report_name, model_file = 'price-model.json', 'ranker.txt'
        metrics = {'recall_at_10': .4, 'ndcg_at_10': .3}
        period = ['2019-11-29T00:00:00Z', '2019-11-30T00:00:00Z']
    else:
        scaled, columns = SCHEMAS[MODEL_FORMAT]
        write(folder / 'logistic.json', {'version': MODEL_FORMAT, 'scaled_columns': scaled, 'columns': columns,
             'mean': [0] * len(scaled), 'scale': [1] * len(scaled), 'coefficients': [0] * len(columns), 'intercept': -2})
        splits = {split: {'input_sha256': str(i) * 64, 'max_event_time_utc': '2019-10-20T22:10:00Z'}
                  for i, split in enumerate(check.PURCHASE_SPLITS.values(), 1)}
        period = ['2019-10-27T00:00:00Z', '2019-11-01T00:00:00Z']
        report = {'training_executed': True, 'mode': 'offline_training', 'model': 'logistic', 'sample': sample,
                  'sample_manifest_sha256': official.MANIFEST_SHA256,
                  'sample_identity_manifest_sha256': official.IDENTITY_SHA256,
                  'training_code': source, 'input_version': 'sequence-input-v1',
                  'train_cutoff_time_utc': '2019-10-20T22:10:00Z', 'splits': splits,
                  'config': {'development_evaluation_period_utc': period}, 'preparation_sha256': 'c' * 64,
                  'config_sha256': 'f' * 64,
                  'files_sha256': {'logistic.json': check.digest(folder / 'logistic.json')}}
        report_name, model_file = 'report.json', 'logistic.json'
        metrics = {'session_weighted_ap': .2, 'session_weighted_brier': .06,
                   'prediction_ap': .19, 'prediction_brier': .065, 'first_coupon_sessions': 1}
        period = ['2019-11-29T00:00:00Z', '2019-11-30T00:00:00Z']
    write(folder / report_name, report)
    model_hash = check.digest(folder / model_file)
    evaluation = {'sample': sample, 'model_sha256': model_hash, 'training_report_sha256': check.digest(folder / report_name),
                  'code_version': source['git_commit'], 'metrics': metrics, 'evaluation_period_utc': period}
    if recommendation:
        evaluation['input_code_version'] = report['input_code_version']
        counts = {'requests': 3, 'with_truth': 1}
        relation = {'retriever_version': 'cf-test', 'source_json_sha256': sha256(b'{"1":[2]}').hexdigest()}
        fixed = {'sources': {'sample': sample['version'], 'user_list_sha256': sample['user_list_sha256']},
                 'period_utc': period, 'counts': counts, 'requests_sha256': 'e'*64, 'relations': relation}
        write(root/'fixed.json', fixed)
        evaluation['fixed_manifest'] = 'fixed.json'
        raw = {'code_version': source['git_commit'], 'metrics': {'lightgbm': metrics}, 'counts': counts,
               'relations': relation, 'inputs_sha256': {'model': model_hash,
                   'model_manifest': evaluation['training_report_sha256'], 'policy': report['checksums']['policy.json'],
                   'requests': 'e'*64, 'fixed_manifest': check.digest(root/'fixed.json')}}
    else:
        counts = {'prediction_rows': 3, 'sessions': 2, 'purchase_sessions': 1}
        raw = {'scope': '177_local_official_2pct_first_offline_holdout', 'period_utc': period,
               'training_commit': source['git_commit'], 'model_sha256': model_hash,
               'config_sha256': report['config_sha256'],
               'input_check': {'roster_sha256': sample['official_user_list_sha256'], 'sampled_sessions_checked': 2},
               'train_validation_development_session_overlap': 0, 'first_purchase_timestamp_excluded': True,
               'evaluation': {**counts, 'models': {'logistic': {'session_weighted_ap': .2,
                   'session_weighted_brier': .06, 'coupon': {'eligible_visits': 1}}}},
               'per_prediction': {'logistic': {'ap': .19, 'brier': .065}}}
    write(root/'source.json', raw)
    evaluation.update(scope='177_submitted_first_evaluation', counts=counts, source_evaluation='source.json',
                      source_evaluation_sha256=check.digest(root/'source.json'))
    receipt = {'deploy_version': ('rec' if recommendation else 'conversion') + '-2026.12.02-1',
               'feature_version': report['input_code_version'] if recommendation else 'sequence-input-v1',
               'dataset_version': sample['version'], 'sample_version': sample['version'],
               'train_cutoff_at': '2019-10-31T23:59:56Z' if recommendation else report['train_cutoff_time_utc'],
               'code_version': source['git_commit'], 'metrics': metrics, 'model_sha256': model_hash,
               'input_tables': check.input_tables('rec_model' if recommendation else 'conversion_model', report)}
    receipt['evaluation_evidence'] = {'source_evaluation_sha256': evaluation['source_evaluation_sha256'],
                                     'period_utc': period, 'counts': counts}
    write(root / 'receipt.json', receipt); write(root / 'evaluation.json', evaluation)
    return folder, report, receipt, evaluation


def relations(root):
    folder = root / 'relations'; folder.mkdir()
    (folder / 'item_neighbors.csv').write_bytes(b'product_id,neighbor_id\n1,2\n')
    (folder / 'neighbors.json').write_bytes(b'{"1":[2]}')
    checks = {name: check.digest(folder / name) for name in ('item_neighbors.csv', 'neighbors.json')}
    common = dict(retriever_version='cf-test', bundle_version='bundle-test', event_db_sha256='events', relation_rows=1)
    export = {**common, 'data_version': 'relation-inputs', 'retriever_snapshots': [{'version':'cf-test','cutoff_ts':1572566400}],
              'checksums': checks}
    generation = {**common, 'manifest_sha256':'relation-inputs', 'relation_csv_sha256':checks['item_neighbors.csv'],
                  'cutoff':'2019-11-01T00:00:00Z',
                  'support':{'cutoff_ts':1572566400,'newest_event_ts':1572566396,'relations':1}}
    verified = {'status':'passed', 'json_batch_matches':True, 'source_json_sha256':checks['neighbors.json'],
                'state':'ready', 'retriever_version':'cf-test', 'relation_rows':1,
                'relation_csv_sha256':checks['item_neighbors.csv'], 'data_cutoff_at':'2019-11-01T00:00:00Z',
                'train_cutoff_at':'2019-10-31T23:59:56Z', 'verified_at':'2026-12-02T10:00:00Z'}
    write(folder / 'manifest.json', export); write(folder / 'export_report.json', generation)
    write(root / 'relation-check.json', verified)
    return folder / 'manifest.json', root / 'relation-check.json'


class PurchasePreflightTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder, self.report, self.receipt, self.evaluation = fixture(self.root)

    def run_check(self):
        return check.preflight('rec_conversion', self.folder, self.root/'receipt.json', self.root/'evaluation.json')

    def test_purchase_real_loader_and_no_publication(self):
        result = self.run_check()
        self.assertEqual(result['status'], 'local_checks_passed')
        self.assertEqual(result['settings']['coupon'], [.1, .3])
        for key in ('mlflow_registered','version_reserved','current_pointer_changed','production_changed'):
            self.assertIs(result[key], False)
        self.assertEqual(result['T-VER-02'], 'current_version_transition_unverified')
        self.assertEqual(check.input_tables('rec_conversion', self.report), self.receipt['input_tables'])

    def test_wrong_evaluation_identity_and_metrics(self):
        for key, value in [('model_sha256','e'*64),('code_version','e'*40),('training_report_sha256','e'*64),
                           ('metrics',{'ap':.9}),('sample',{**self.evaluation['sample'],'users':4}),
                           ('scope','177_model_on_168_development'),('counts',{}),
                           ('source_evaluation_sha256','e'*64),
                           ('evaluation_period_utc',['2019-10-27T00:00:00Z','2019-11-01T00:00:00Z'])]:
            with self.subTest(key=key):
                write(self.root/'evaluation.json', {**self.evaluation,key:value})
                with self.assertRaises(ValueError): self.run_check()

    def test_missing_or_modified_training_evidence(self):
        for key, value in [('training_executed',False),('training_code',{**self.report['training_code'],'source_sha256':'x'}),
                           ('training_code',{**self.report['training_code'],'files_sha256':{'ml/example.py':'invalid'}}),
                           ('mode','input_check'),('train_cutoff_time_utc','2019-10-21T00:00:00Z')]:
            with self.subTest(key=key):
                write(self.folder/'report.json',{**self.report,key:value})
                write(self.root/'evaluation.json',{**self.evaluation,'training_report_sha256':check.digest(self.folder/'report.json')})
                with self.assertRaises(ValueError): self.run_check()

    def test_wrong_receipt_file_cutoff_and_tag(self):
        for key, value in [('input_tables',{'behavior_clean':0}),('train_cutoff_at','2019-10-21T00:00:00Z'),
                           ('dataset_version','another'),('feature_version','another'),('code_version','unknown')]:
            with self.subTest(key=key):
                write(self.root/'receipt.json',{**self.receipt,key:value})
                with self.assertRaises(ValueError): self.run_check()

    def test_changed_model_is_rejected(self):
        (self.folder/'logistic.json').write_bytes(b'{}')
        with self.assertRaises(ValueError): self.run_check()

    def test_primary_metrics_are_bound_to_submitted_source_not_copied_numbers(self):
        metrics = {**self.evaluation['metrics'], 'session_weighted_ap': .99}
        write(self.root/'evaluation.json', {**self.evaluation, 'metrics': metrics})
        write(self.root/'receipt.json', {**self.receipt, 'metrics': metrics})
        with self.assertRaisesRegex(ValueError, 'original result'): self.run_check()

    def test_changed_source_is_rejected_even_when_wrapper_and_receipt_match(self):
        (self.root/'source.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'checksum'): self.run_check()

    def test_original_sample_config_and_leakage_are_checked(self):
        raw = check.read(self.root/'source.json')
        for change in ({'config_sha256': 'e'*64}, {'train_validation_development_session_overlap': 1},
                       {'first_purchase_timestamp_excluded': False},
                       {'input_check': {'roster_sha256': 'e'*64, 'sampled_sessions_checked': 2}}):
            with self.subTest(change=change):
                write(self.root/'source.json', {**raw, **change})
                checksum = check.digest(self.root/'source.json')
                write(self.root/'evaluation.json', {**self.evaluation, 'source_evaluation_sha256': checksum})
                write(self.root/'receipt.json', {**self.receipt, 'evaluation_evidence': {
                    **self.receipt['evaluation_evidence'], 'source_evaluation_sha256': checksum}})
                with self.assertRaises(ValueError): self.run_check()

    def test_receipt_cannot_identify_another_evaluation(self):
        write(self.root/'receipt.json', {**self.receipt, 'evaluation_evidence': {}})
        with self.assertRaisesRegex(ValueError, 'Receipt does not identify'): self.run_check()

    def test_evaluation_cannot_overlap_development_even_with_matching_receipt(self):
        raw = check.read(self.root/'source.json')
        period = ['2019-10-31T23:59:59Z', '2019-11-30T00:00:00Z']
        write(self.root/'source.json', {**raw, 'period_utc': period})
        checksum = check.digest(self.root/'source.json')
        write(self.root/'evaluation.json', {**self.evaluation, 'evaluation_period_utc': period,
                                            'source_evaluation_sha256': checksum})
        write(self.root/'receipt.json', {**self.receipt, 'evaluation_evidence': {
            **self.receipt['evaluation_evidence'], 'period_utc': period, 'source_evaluation_sha256': checksum}})
        with self.assertRaisesRegex(ValueError, 'overlaps model selection'): self.run_check()

    def test_self_selected_sample_cannot_pass_by_changing_all_metadata(self):
        sample = {**self.report['sample'], 'user_list_sha256': 'e'*64}
        write(self.folder/'report.json', {**self.report, 'sample': sample})
        write(self.root/'evaluation.json', {**self.evaluation, 'sample': sample,
                    'training_report_sha256': check.digest(self.folder/'report.json')})
        with self.assertRaisesRegex(ValueError, 'Official 2%'): self.run_check()

    def test_cli_refuses_to_overwrite_any_existing_output(self):
        with patch('sys.argv',['preflight','--model-name','rec_conversion','--training-folder',str(self.folder),
                    '--receipt',str(self.root/'receipt.json'),'--evaluation',str(self.root/'evaluation.json'),
                    '--out',str(self.root/'receipt.json')]), self.assertRaises(FileExistsError):
            check.main()


class RecommendationPreflightTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.folder, self.report, self.receipt, self.evaluation = fixture(self.root, True)
        self.export, self.verified = relations(self.root)
        # Task 177 tests actual LightGBM decoding. These tests isolate receipt/DB binding, without fitting.
        self.loader = self.enterContext(patch('ml.rec_model.lineage.load_team_ranker'))
        self.enterContext(patch('ml.trial_registry.read_ranker'))

    def run_check(self):
        return check.preflight('rec_recommendation',self.folder,self.root/'receipt.json',self.root/'evaluation.json',
                               relation_export=self.export,relation_check=self.verified)

    def test_component_times_are_separate_and_verified_at_is_not_a_training_time(self):
        result = self.run_check()
        times = result['input_times']
        self.assertEqual(times['ranker_training_last_action_utc'],'2019-10-24T22:27:27+00:00')
        self.assertEqual(times['early_stopping_last_action_utc'],'2019-10-31T19:50:11+00:00')
        self.assertEqual(times['relation_db_last_action_utc'],times['registration_train_cutoff_at'])
        self.assertEqual(times['registration_train_cutoff_at'],'2019-10-31T23:59:56+00:00')
        self.loader.assert_called_once()
        self.assertFalse(result['production_changed'])

    def test_legacy_or_stub_model_and_wrong_input_contract_are_blocked(self):
        for key,value in [('training_executed',False),('input_route','offline'),('input_code_version','old'),
                          ('bundle_scope','offline_candidate'),('code_version','c'*40)]:
            with self.subTest(key=key):
                write(self.folder/'price-model.json',{**self.report,key:value})
                write(self.root/'evaluation.json',{**self.evaluation,'training_report_sha256':check.digest(self.folder/'price-model.json')})
                with self.assertRaises(ValueError): self.run_check()

    def test_prior_model_evaluation_cannot_be_reused(self):
        for change in ({'input_code_version':'old'},{'model_sha256':'a'*64},
                       {'evaluation_period_utc':['2019-10-30T00:00:00Z','2019-10-31T00:00:00Z']}):
            with self.subTest(change=change):
                write(self.root/'evaluation.json',{**self.evaluation,**change})
                with self.assertRaises(ValueError): self.run_check()

    def test_metrics_and_fixed_request_manifest_are_checked(self):
        write(self.root/'evaluation.json', {**self.evaluation, 'metrics': {'recall_at_10': .99}})
        write(self.root/'receipt.json', {**self.receipt, 'metrics': {'recall_at_10': .99}})
        with self.assertRaisesRegex(ValueError, 'original result'): self.run_check()
        write(self.root/'evaluation.json', self.evaluation)
        write(self.root/'receipt.json', self.receipt)
        (self.root/'fixed.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError, 'checksum'): self.run_check()

    def test_fixed_manifest_sample_is_checked_after_its_hash_matches(self):
        fixed = check.read(self.root/'fixed.json')
        fixed['sources']['user_list_sha256'] = 'e'*64
        write(self.root/'fixed.json', fixed)
        raw = check.read(self.root/'source.json')
        raw['inputs_sha256']['fixed_manifest'] = check.digest(self.root/'fixed.json')
        write(self.root/'source.json', raw)
        checksum = check.digest(self.root/'source.json')
        write(self.root/'evaluation.json', {**self.evaluation, 'source_evaluation_sha256': checksum})
        write(self.root/'receipt.json', {**self.receipt, 'evaluation_evidence': {
            **self.receipt['evaluation_evidence'], 'source_evaluation_sha256': checksum}})
        with self.assertRaisesRegex(ValueError, 'fixed evaluation inputs'): self.run_check()

    def test_database_proof_and_export_files_must_match(self):
        original = check.read(self.verified)
        for change in ({'state':'loading'},{'relation_rows':12},{'train_cutoff_at':'2026-12-02T10:00:00Z'},
                       {'retriever_version':'another'}):
            with self.subTest(change=change):
                write(self.verified,{**original,**change})
                with self.assertRaises(ValueError): self.run_check()
        write(self.verified,original)
        (self.export.parent/'neighbors.json').write_bytes(b'{}')
        with self.assertRaisesRegex(ValueError,'checksum'): self.run_check()

    def test_relation_before_fitted_inputs_cannot_supply_registration_cutoff(self):
        verified = check.read(self.verified); generation = check.read(self.export.parent/'export_report.json')
        verified['train_cutoff_at'] = '2019-10-30T00:00:00Z'
        generation['support']['newest_event_ts'] = 1572393600
        write(self.verified,verified); write(self.export.parent/'export_report.json',generation)
        write(self.root/'receipt.json',{**self.receipt,'train_cutoff_at':self.report['train_cutoff_time_utc']})
        with self.assertRaisesRegex(ValueError,'action times differ'): self.run_check()


if __name__ == '__main__':
    unittest.main()
