"""Exercise registration order with in-memory clients, without team registration."""
from contextlib import ExitStack, redirect_stdout
from io import BytesIO, StringIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ml import trial_registry as registry
from ml.conversion_model.models.logistic.model import MODEL_FORMAT, SCHEMAS


class TestExperimentOrder(unittest.TestCase):
    def setUp(self):
        from botocore.exceptions import ClientError
        from mlflow.exceptions import MlflowException

        self.ClientError, self.MlflowException = ClientError, MlflowException
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        scaled, columns = SCHEMAS[MODEL_FORMAT]
        raw = registry.encode(dict(version=MODEL_FORMAT, scaled_columns=scaled, columns=columns,
                                   mean=[0]*len(scaled), scale=[1]*len(scaled),
                                   coefficients=[0]*len(columns), intercept=-2))
        (self.folder / 'logistic.json').write_bytes(raw)
        self.receipt = dict(deploy_version='conversion-2026.12.04-1', feature_version='sequence-input-v1',
                            dataset_version='unit-fixture', sample_version='unit-fixture', code_version='1'*40,
                            train_cutoff_at='2019-10-20T23:29:16Z', input_tables={'behavior_clean': 0},
                            model_sha256=registry.digest(raw), metrics={'ap': .23})
        report = dict(input_version='sequence-input-v1', files_sha256={'logistic.json': registry.digest(raw)},
                      sample={'version': 'unit-fixture'})
        (self.folder / 'report.json').write_bytes(registry.encode(report))
        self.report_bytes = registry.encode(report)
        files, _ = registry.training_files('conversion_model', self.folder, self.receipt, None)
        self.score = registry.probe_score('conversion_model', registry.ServingBundle(files['purchase.json']))
        self.objects, self.order, self.aliases = {}, [], {}
        self.fail_suffix, self.fail_status, self.fail_body = None, 412, b'conflict'
        self.s3, self.client = Mock(), Mock()
        self.s3.exceptions.ClientError = ClientError
        self.s3.put_object.side_effect = self.put
        self.s3.get_object.side_effect = self.get
        self.client.tracking_uri = 'http://unit-test.invalid'
        self.client.get_registered_model.side_effect = lambda *a: SimpleNamespace(tags={}, aliases=dict(self.aliases))
        self.client.create_experiment.side_effect = self.create_experiment
        self.client.create_run.side_effect = self.create_run
        self.client.get_run.return_value = SimpleNamespace(
            data=SimpleNamespace(tags={'trial_id': 'test'}, metrics=self.receipt['metrics']),
            info=SimpleNamespace(artifact_uri='file:///unit-test'))
        self.version = SimpleNamespace(version='1', run_id='run', tags=registry.tags_for('conversion_model', self.receipt))
        self.client.get_model_version_by_alias.return_value = self.version
        self.client.set_registered_model_alias.side_effect = lambda name, alias, value: self.aliases.update({alias: value})
        self.stack = self.enterContext(ExitStack())
        for name in ('get_registry_uri', 'get_tracking_uri'):
            self.stack.enter_context(patch('mlflow.' + name, return_value=self.client.tracking_uri))
        self.stack.enter_context(patch.object(registry, 'candidate_lock', return_value=ExitStack()))
        self.ready = self.stack.enter_context(patch.object(registry, 'ready_model_version', return_value=None))
        self.submit = self.stack.enter_context(patch.object(registry, 'submit_model_version', return_value=self.version))
        self.stack.enter_context(patch.object(registry, 'check_registered_artifacts', return_value=self.score))

    def put(self, **kw):
        self.assertEqual(kw['IfNoneMatch'], '*')
        key = kw['Key']
        self.order.append('put:' + key.rsplit('/', 1)[-1])
        if self.fail_suffix and key.endswith(self.fail_suffix):
            if self.fail_status in (409, 412):
                self.objects.setdefault(key, self.fail_body)
            raise self.ClientError({'ResponseMetadata': {'HTTPStatusCode': self.fail_status},
                                    'Error': {'Code': str(self.fail_status)}}, 'PutObject')
        if key in self.objects:
            raise self.ClientError({'ResponseMetadata': {'HTTPStatusCode': 412},
                                    'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
        self.objects[key] = kw['Body']

    def get(self, **kw):
        if kw['Key'] not in self.objects:
            raise self.ClientError({'ResponseMetadata': {'HTTPStatusCode': 404},
                                    'Error': {'Code': 'NoSuchKey'}}, 'GetObject')
        return {'Body': BytesIO(self.objects[kw['Key']]), 'ETag': 'unit-etag'}

    def create_experiment(self, name):
        self.order.append('experiment')
        return 'experiment'

    def create_run(self, experiment_id, **kw):
        self.order.append('run')
        return SimpleNamespace(info=SimpleNamespace(run_id='run'))

    def call_cli(self, shared=True):
        (self.folder / 'receipt.json').write_bytes(registry.encode(self.receipt))
        if not shared:
            self.client.get_registered_model.side_effect = lambda *a: SimpleNamespace(
                tags={'isolated_trial': 'test'}, aliases=dict(self.aliases))
        argv = ['registry', '--model-name', 'rec_conversion', '--training-folder', str(self.folder),
                '--receipt', str(self.folder/'receipt.json'), '--trial-id', 'test', '--bucket', 'unit-bucket',
                '--shared-tracking-uri' if shared else '--trial-tracking-uri', self.client.tracking_uri]
        output = StringIO()
        # Only the official-input gate is stubbed: these are explicit unit fixtures, not training evidence.
        with patch.object(registry, 'validate_official_training'), patch('sys.argv', argv), \
                patch('boto3.client', return_value=self.s3), patch('mlflow.MlflowClient', return_value=self.client), \
                patch('mlflow.set_tracking_uri'), patch('mlflow.set_registry_uri'), \
                patch.object(registry, 'read_training_report', wraps=registry.read_training_report) as read, \
                redirect_stdout(output):
            registry.main()
        read.assert_called_once_with('conversion_model', self.folder)
        return json.loads(output.getvalue())

    def assert_no_registration(self):
        self.client.create_experiment.assert_not_called()
        self.client.create_run.assert_not_called()
        self.submit.assert_not_called()
        self.client.set_registered_model_alias.assert_not_called()
        self.client.delete_experiment.assert_not_called()
        self.assertFalse(any(key.endswith('/current.json') for key in self.objects))

    def test_receipt_object_conflict_creates_no_experiment(self):
        self.fail_suffix = 'training-receipt.json'
        with self.assertRaisesRegex(ValueError, 'Existing S3 object differs'):
            self.call_cli()
        self.assert_no_registration()

    def test_model_object_conflict_creates_no_experiment(self):
        self.fail_suffix = 'purchase.json'
        with self.assertRaisesRegex(ValueError, 'Existing S3 object differs'):
            self.call_cli(shared=False)
        self.assert_no_registration()

    def test_conditional_write_race_creates_no_experiment(self):
        self.fail_suffix, self.fail_status = 'training-receipt.json', 409
        with self.assertRaisesRegex(ValueError, 'Existing S3 object differs'):
            self.call_cli()
        self.assert_no_registration()

    def test_permission_failure_creates_no_experiment(self):
        self.fail_suffix, self.fail_status = 'purchase.json', 403
        with self.assertRaises(self.ClientError):
            self.call_cli()
        self.assert_no_registration()

    def test_conflicting_receipt_tags_creates_no_experiment(self):
        self.receipt['train_data_version'] = 'other'
        with self.assertRaisesRegex(ValueError, 'Conflicting dataset'):
            self.call_cli()
        self.assert_no_registration()

    def test_missing_metadata_creates_no_experiment(self):
        del self.receipt['code_version']
        with self.assertRaisesRegex(ValueError, 'Missing required'):
            self.call_cli()
        self.assert_no_registration()

    def test_candidate_conflict_creates_no_experiment(self):
        self.aliases['candidate'] = 'other'
        with self.assertRaisesRegex(ValueError, 'different candidate'):
            self.call_cli()
        self.assertEqual(self.aliases, {'candidate': 'other'})
        self.assert_no_registration()

    def test_shared_cli_creates_experiment_after_immutable_files_and_reloads(self):
        result = self.call_cli()
        self.assertLess(self.order.index('put:purchase.json'), self.order.index('experiment'))
        self.assertLess(self.order.index('experiment'), self.order.index('run'))
        self.assertEqual(result['probe_score'], self.score)
        self.assertEqual(result['models_uri'], 'models:/rec_conversion/1')

    def test_dedicated_cli_creates_experiment_after_immutable_files(self):
        self.call_cli(shared=False)
        self.assertLess(self.order.index('put:purchase.json'), self.order.index('experiment'))

    def test_identical_retry_reuses_version_without_new_experiment(self):
        first = self.call_cli()
        self.ready.return_value = self.version
        self.client.create_experiment.reset_mock()
        self.client.create_run.reset_mock()
        second = self.call_cli()
        self.assertEqual(first, second)
        self.client.create_experiment.assert_not_called()
        self.client.create_run.assert_not_called()

    def test_existing_experiment_is_reused(self):
        from mlflow.protos.databricks_pb2 import RESOURCE_ALREADY_EXISTS
        self.client.create_experiment.side_effect = self.MlflowException('exists', error_code=RESOURCE_ALREADY_EXISTS)
        self.client.get_experiment_by_name.return_value = SimpleNamespace(experiment_id='existing')
        self.call_cli()
        self.assertEqual(self.client.create_run.call_args.args, ('existing',))

    def test_worker_explicit_experiment_id_is_preserved(self):
        registry.register_trial(self.s3, 'unit-bucket', 'test', self.client, 'worker-experiment',
                                'conversion_model', self.folder, self.receipt, shared=True,
                                report_bytes=self.report_bytes)
        self.client.create_experiment.assert_not_called()
        self.assertEqual(self.client.create_run.call_args.args, ('worker-experiment',))


if __name__ == '__main__':
    unittest.main()
