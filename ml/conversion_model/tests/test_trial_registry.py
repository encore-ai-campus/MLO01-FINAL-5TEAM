import io
from hashlib import sha256
import unittest
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from ml.conversion_model.models.logistic.model import MODEL_FORMAT, SCHEMAS
from ml.conversion_model.models.logistic.bundle_registry import encode, fetch_bundle, purchase_payload
from ml.trial_registry import check_relation_cutoff, read_trial, register_trial, registry_metrics, tags_for, verify_relation


class TestTrialRegistry(unittest.TestCase):
    def test_official_evaluation_names_map_without_changing_source(self):
        source = {'recall@10': 0.5833333333333334, 'ndcg@10': 0.47864214881399675}
        original = dict(source)
        self.assertEqual(registry_metrics(source), {'recall_at_10': source['recall@10'], 'ndcg_at_10': source['ndcg@10']})
        self.assertEqual(source, original)
        purchase = {'session_weighted_ap': .23, 'session_weighted_brier': .04, 'first_coupon_sessions': 158}
        self.assertEqual(registry_metrics(purchase), purchase)

    def test_metric_name_collision_fails_even_when_values_match(self):
        for metrics in ({'recall@10': .5, 'recall_at_10': .5}, {'ndcg@10': .4, 'ndcg_at_10': .3}):
            with self.subTest(metrics=metrics), self.assertRaisesRegex(ValueError, 'Conflicting'):
                tags_for('conversion_model', {**self.receipt, 'metrics': metrics})

    def test_unknown_metric_name_fails_before_external_writes(self):
        s3, client = Mock(), Mock()
        with self.assertRaisesRegex(ValueError, 'Unsupported MLflow metric name'):
            register_trial(s3, 'bucket', 'trial', client, 'experiment', 'conversion_model', self.model_path.parent,
                           {**self.receipt, 'metrics': {'recall@20': .5}})
        self.assertFalse(s3.mock_calls or client.mock_calls)

    def setUp(self):
        scaled, columns = SCHEMAS[MODEL_FORMAT]
        self.model_path = Path(self.enterContext(TemporaryDirectory())) / 'logistic.json'
        self.model_path.write_text(json.dumps({
            'version': MODEL_FORMAT, 'scaled_columns': scaled, 'columns': columns,
            'mean': [0] * len(scaled), 'scale': [1] * len(scaled),
            'coefficients': [0] * len(columns), 'intercept': -2,
        }), encoding='utf-8')
        self.digest = sha256(self.model_path.read_bytes()).hexdigest()
        self.report = {'input_version': 'sequence-input-v1', 'files_sha256': {'logistic.json': self.digest}}
        self.receipt = dict(deploy_version='conversion-2026.11.29-1', feature_version='sequence-input-v1',
                            train_data_version='test-v1', train_cutoff_time_utc='2019-10-20T22:10:00Z',
                            code_version='1'*40, input_tables={'behavior_clean': 0}, metrics={'ap': .23})

    def test_october_and_legacy_sha_fields_and_agreement(self):
        for record in (self.report, {'input_version': 'sequence-input-v1', 'models': {'logistic': {'sha256': self.digest}}},
                       {**self.report, 'models': {'logistic': {'sha256': self.digest}}}):
            _, bundle = purchase_payload(self.model_path, record)
            self.assertEqual(bundle.model.artifact_sha256, self.digest)
        for record in ({'input_version': 'v'}, {**self.report, 'files_sha256': {'logistic.json': 'bad'}},
                       {**self.report, 'models': {'logistic': {'sha256': None}}},
                       {**self.report, 'models': {'logistic': {'sha256': 'f'*64}}}):
            with self.assertRaisesRegex(ValueError, 'artifact'):
                purchase_payload(self.model_path, record)

    def test_registered_fields_and_provenance_fail_closed(self):
        self.assertEqual(tags_for('conversion_model', self.receipt)['code_version'], '1'*40)
        for key in self.receipt:
            modified = self.receipt.copy()
            del modified[key]
            with self.subTest(key=key), self.assertRaises(ValueError):
                tags_for('conversion_model', modified)
        for key, value in [('train_cutoff_time_utc','2019-10-20T22:00:00'),('train_data_version','  '),
                           ('code_version','v1'),('deploy_version','rec-2026.11.29-1'),('metrics',{'ap':float('nan')}),
                           ('input_tables',{'behavior_clean':True}), ('input_tables',{'behavior_clean':-1})]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                tags_for('conversion_model',{**self.receipt,key:value})

    def test_registration_publishes_only_current_glossary_tags(self):
        current = dict(self.receipt)
        current['dataset_version'] = current.pop('train_data_version')
        current['train_cutoff_at'] = current.pop('train_cutoff_time_utc')
        for name, deploy in [('rec_conversion', 'conversion-2026.11.29-1'),
                             ('rec_recommendation', 'rec-2026.11.29-1')]:
            tags = tags_for(name, {**current, 'deploy_version': deploy})
            self.assertEqual(set(tags), {'deploy_version', 'dataset_version', 'train_cutoff_at',
                                         'feature_version', 'code_version'})
            self.assertEqual(tags, tags_for(name, {**self.receipt, 'deploy_version': deploy}))
        for conflict in ({'train_data_version': 'another'}, {'train_cutoff_time_utc': '2019-10-21T00:00:00Z'}):
            with self.assertRaises(ValueError):
                tags_for('rec_conversion', {**current, **conflict})

    def test_service_pins_the_same_s3_deploy_version(self):
        raw, _ = purchase_payload(self.model_path, self.report)
        s3=Mock()
        s3.get_object.side_effect=lambda **kw: {'Body':io.BytesIO(raw),'ETag':'etag'}
        pointer={'bundle_sha256':sha256(raw).hexdigest(),'bundle_key':'bundle','mlflow_model':'conversion_model',
                 'conversion_model_version':'conversion-2026.11.29-1','settings':{'coupon':[.1,.3],'input_version':'sequence-input-v1'}}
        features = {'sequence_actions':1,'same_product_view_run':1,'product_switch_rate':0,
                    'returned_to_product':0,'last_pair':'unknown','product_pattern':'unknown'}
        for model in (read_trial(s3,'bucket',pointer), fetch_bundle(s3,'bucket',pointer)):
            self.assertEqual(model.predict(features)['conversion_model_version'],pointer['conversion_model_version'])
        current = read_trial(s3, 'bucket', {**pointer, 'mlflow_model': 'rec_conversion'})
        self.assertEqual(current.predict(features)['conversion_model_version'], pointer['conversion_model_version'])
        with self.assertRaises(ValueError):
            read_trial(s3,'bucket',{**pointer,'bundle_sha256':'0'*64})
        with self.assertRaises(ValueError):
            read_trial(s3,'bucket',{**pointer,'conversion_model_version':''})

    def test_generation_report_in_native_export_and_handoff(self):
        from ml.rec_model.relation_provenance import read_generation_report
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            bundle = root / 'bundles/example'
            bundle.mkdir(parents=True)
            (root / 'export-relations-example.json').write_bytes(b'{"source":"native"}')
            self.assertEqual(read_generation_report(bundle), {'source':'native'})
            (bundle / 'export_report.json').write_bytes(b'{"source":"handoff"}')
            self.assertEqual(read_generation_report(bundle), {'source':'handoff'})

    def test_relation_must_be_ready_and_identical(self):
        common = dict(retriever_version='v', bundle_version='b', event_db_sha256='events', relation_rows=2)
        export = {**common, 'data_version': 'inputs', 'retriever_snapshots': [{'version':'v','cutoff_ts':1572566400}],
                  'checksums': {'item_neighbors.csv':'cc','neighbors.json':'nn'}}
        generation = {**common, 'manifest_sha256':'inputs', 'relation_csv_sha256':'cc',
                      'cutoff':'2019-11-01T00:00:00Z',
                      'support':{'cutoff_ts':1572566400,'newest_event_ts':1572566396,'relations':2}}
        result = {'state':'ready','retriever_version':'v','relation_rows':2,'relation_csv_sha256':'cc',
                  'data_cutoff_utc':'2019-11-01T00:00:00Z','train_cutoff_time_utc':'2019-10-31T23:59:56Z'}
        proof = {'json_batch_matches':True,'source_json_sha256':'nn'}
        verified = verify_relation(export, {**proof, **result}, generation)
        self.assertEqual(verified['retriever_version'], 'v')
        current = dict(result)
        current['train_cutoff_at'] = current.pop('train_cutoff_time_utc')
        current['data_cutoff_at'] = current.pop('data_cutoff_utc')
        self.assertEqual(verify_relation(export, {**proof, **current}, generation), verified)
        self.assertIn('data_cutoff_at', verified)
        with self.assertRaises(ValueError):
            verify_relation(export, {**proof, **current, 'data_cutoff_utc': '2030-01-01T00:00:00Z'}, generation)
        self.assertEqual(verify_relation(export, {**proof, 'status':'passed', 'result':result}, generation), verified)
        for key, value in [('state','loading'), ('relation_rows',1), ('relation_csv_sha256','bad'),
                           ('retriever_version','other'), ('train_cutoff_time_utc', None),
                           ('train_cutoff_time_utc','2019-11-01T00:00:00Z'),
                           ('data_cutoff_utc','2030-01-01T00:00:00Z'), ('data_cutoff_utc','2019-11-01T00:00:00')]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                verify_relation(export, {**proof, **result, key:value}, generation)
        for invalid in ({**proof, **result, 'status':'failed'}, {**proof, 'result':result}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                verify_relation(export, invalid, generation)
        for change in ({'retriever_version':'other'}, {'cutoff':'2030-01-01T00:00:00Z'},
                       {'support':{**generation['support'],'newest_event_ts':1572566400}}):
            with self.subTest(change=change), self.assertRaises(ValueError):
                verify_relation(export, {**proof, **result}, {**generation, **change})

    def test_direct_registration_rejects_missing_timestamp_before_external_writes(self):
        s3, client = Mock(), Mock()
        rec = {**self.receipt, 'deploy_version':'rec-2026.11.29-1'}
        with self.assertRaises(ValueError):
            register_trial(s3, 'bucket', 'trial', client, 'experiment', 'rec_model', self.model_path.parent, rec,
                           relation={'data_cutoff_utc':'2019-11-01T00:00:00Z'}, relation_status=lambda value: True)
        self.assertFalse(s3.mock_calls or client.mock_calls)

    def test_relation_db_and_mlflow_must_share_the_same_actual_last_action(self):
        s3, client = Mock(), Mock()
        rec = {**self.receipt, 'deploy_version':'rec-2026.11.29-1'}
        relation = {'data_cutoff_utc':'2019-11-01T00:00:00Z', 'train_cutoff_time_utc':'2019-10-31T23:59:56Z'}
        with self.assertRaisesRegex(ValueError, 'times differ'):
            register_trial(s3, 'bucket', 'test', client, 'experiment', 'rec_model', self.model_path.parent, rec,
                           relation=relation, relation_status=lambda value: True)
        self.assertFalse(s3.mock_calls or client.mock_calls)
        check_relation_cutoff(relation, {**rec, 'train_cutoff_time_utc':'2019-10-31T23:59:56+00:00'})

    def test_unready_relation_blocks_before_ranker_download(self):
        meta={'settings':{'retriever_version':'v'},'relation':{'retriever_version':'v'}}
        data=encode(meta)
        pointer={'mlflow_model':'rec_model','rec_model_version':'rec-2026.11.29-1',
                 'bundle_key':'a/b/manifest.json','bundle_sha256':sha256(data).hexdigest(),'settings':meta['settings']}
        s3=Mock()
        s3.get_object.side_effect=lambda **kw:{'Body':io.BytesIO(data),'ETag':'etag'}
        with self.assertRaisesRegex(ValueError,'relation'):
            read_trial(s3,'b',pointer,lambda _:False)
        self.assertEqual(s3.get_object.call_count,1)


if __name__ == '__main__':
    unittest.main()
