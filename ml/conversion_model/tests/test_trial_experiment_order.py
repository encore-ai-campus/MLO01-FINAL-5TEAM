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
        self.client.get_experiment_by_name.return_value = SimpleNamespace(experiment_id='experiment')
        self.client.create_run.side_effect = self.create_run
        self.client.search_runs.return_value = []
        self.client.log_metric.side_effect = lambda run, key, value: self.run.data.metrics.update({key: value})
        self.client.set_terminated.side_effect = lambda run, status='FINISHED': setattr(self.run.info, 'status', status)
        self.version = SimpleNamespace(version='1', run_id='run', tags=registry.tags_for('conversion_model', self.receipt))
        self.client.get_model_version_by_alias.return_value = self.version
        self.client.set_registered_model_alias.side_effect = lambda name, alias, value: self.aliases.update({alias: value})
        self.stack = self.enterContext(ExitStack())
        for name in ('get_registry_uri', 'get_tracking_uri'):
            self.stack.enter_context(patch('mlflow.' + name, return_value=self.client.tracking_uri))
        self.stack.enter_context(patch.object(registry, 'candidate_lock', return_value=ExitStack()))
        self.ready = self.stack.enter_context(patch.object(registry, 'ready_model_version', return_value=None))
        self.real_submit = registry.submit_model_version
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
        self.run = SimpleNamespace(data=SimpleNamespace(tags=dict(kw['tags']), metrics={}),
                                   info=SimpleNamespace(run_id='run', experiment_id=experiment_id,
                                                        artifact_uri='file:///unit-test',
                                                        lifecycle_stage='active', status='RUNNING'))
        self.client.get_run.return_value = self.run
        self.client.search_runs.return_value = [self.run]
        return self.run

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

    def test_ready_version_requires_matching_experiment_and_reservation(self):
        self.call_cli()
        self.ready.return_value = self.version
        key = next(k for k in self.objects if k.endswith('/registration/run.json'))
        for reservation in (None, b'{}'):
            with self.subTest(reservation=reservation), patch.dict(self.objects):
                if reservation is None:
                    del self.objects[key]
                else:
                    self.objects[key] = reservation
                before = dict(self.objects)
                with self.assertRaisesRegex(ValueError, 'run reservation'):
                    self.call_cli()
                self.assertEqual(self.objects, before)
        with patch.object(self.run.info, 'experiment_id', 'different'):
            with self.assertRaisesRegex(ValueError, 'provenance differs'):
                self.call_cli()
        for experiment in (None, SimpleNamespace(experiment_id='different')):
            self.client.get_experiment_by_name.return_value = experiment
            with self.assertRaisesRegex(ValueError, 'experiment not found|run reservation'):
                self.call_cli()
        self.client.create_experiment.assert_called_once()
        self.client.create_run.assert_called_once()
        self.client.set_registered_model_alias.assert_called_once()
        self.submit.assert_called_once()

    def test_worker_never_reuses_a_version_from_another_experiment(self):
        def register(experiment):
            return registry.register_trial(self.s3, 'unit-bucket', 'test', self.client, experiment,
                                           'conversion_model', self.folder, self.receipt, shared=True)

        original = register('worker')
        self.ready.return_value = self.version
        self.assertEqual(register('worker'), original)
        with self.assertRaisesRegex(ValueError, 'run reservation'):
            register('other')
        self.client.get_experiment_by_name.assert_not_called()
        self.client.create_run.assert_called_once()
        self.submit.assert_called_once()

    def test_finished_run_must_match_every_provenance_tag(self):
        self.call_cli()
        self.ready.return_value = self.version
        saved = dict(self.objects)
        for key in (*registry.REQUIRED_TAGS, 'trial_id', 'receipt_sha256', 'bundle_sha256'):
            with self.subTest(tag=key), patch.dict(self.run.data.tags, {key: 'different'}):
                with self.assertRaisesRegex(ValueError, 'provenance differs'):
                    self.call_cli()
        self.assertEqual(self.objects, saved)
        self.client.create_run.assert_called_once()
        self.client.set_registered_model_alias.assert_called_once()
        self.submit.assert_called_once()

    def test_only_legacy_finished_run_can_lack_both_hash_tags(self):
        first = self.call_cli()
        self.ready.return_value = self.version
        for key in ('receipt_sha256', 'bundle_sha256'):
            del self.run.data.tags[key]
            with self.assertRaisesRegex(ValueError, 'provenance differs'):
                self.call_cli()
        # Older registrations have the required tags and artifacts, but no run reservation.
        del self.objects[next(k for k in self.objects if k.endswith('/registration/run.json'))]
        legacy = dict(self.run.data.tags)
        self.assertEqual(self.call_cli(), first)
        self.assertEqual(self.run.data.tags, legacy)
        self.run.info.status = 'FAILED'
        with self.assertRaisesRegex(ValueError, 'provenance differs'):
            self.call_cli()
        self.client.create_run.assert_called_once()
        self.submit.assert_called_once()

    def test_lost_run_creation_reply_reuses_the_same_run(self):
        def create_then_disconnect(*args, **kwargs):
            self.create_run(*args, **kwargs)
            raise TimeoutError

        self.client.create_run.side_effect = create_then_disconnect
        with self.assertRaises(TimeoutError):
            self.call_cli()
        self.assertEqual(self.call_cli()['run_id'], 'run')
        self.client.create_run.assert_called_once()
        self.submit.assert_called_once()

    def test_unconfirmed_run_creation_never_creates_twice(self):
        self.client.create_run.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.call_cli()
        with self.assertRaisesRegex(RuntimeError, 'creation is unresolved'):
            self.call_cli()
        self.client.create_run.assert_called_once()
        self.submit.assert_not_called()

    def test_lost_artifact_upload_reuses_run_and_metrics(self):
        self.client.log_artifacts.side_effect = [TimeoutError, None]
        with self.assertRaises(TimeoutError):
            self.call_cli()
        self.assertEqual(self.run.info.status, 'FAILED')
        self.assertEqual(self.call_cli()['run_id'], 'run')
        self.assertEqual(self.run.info.status, 'FINISHED')
        self.client.create_run.assert_called_once()
        self.client.log_metric.assert_called_once_with('run', 'ap', .23)
        self.submit.assert_called_once()

    def test_conflicting_or_ambiguous_run_stops_before_reuse(self):
        self.client.log_artifacts.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.call_cli()
        self.client.search_runs.return_value = [self.run, self.run]
        with self.assertRaisesRegex(ValueError, 'Ambiguous'):
            self.call_cli()
        self.client.search_runs.return_value = [self.run]
        self.run.data.metrics['ap'] = .1
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.call_cli()
        self.run.data.metrics['ap'] = .23
        self.run.data.tags['receipt_sha256'] = '0'*64
        with self.assertRaisesRegex(ValueError, 'differs'):
            self.call_cli()
        self.client.create_run.assert_called_once()
        self.client.log_artifacts.assert_called_once()
        self.submit.assert_not_called()

    def test_lost_version_creation_reply_finishes_original_run(self):
        def create_then_disconnect(*args, **kwargs):
            self.ready.return_value = self.version
            raise TimeoutError

        self.submit.side_effect = self.real_submit
        self.client.create_model_version.side_effect = create_then_disconnect
        with self.assertRaises(TimeoutError):
            self.call_cli()
        self.assertEqual(self.run.info.status, 'FAILED')
        self.assertEqual(self.call_cli()['mlflow_version'], '1')
        self.assertEqual(self.run.info.status, 'FINISHED')
        self.client.create_run.assert_called_once()
        self.client.create_model_version.assert_called_once()
        self.client.log_artifacts.assert_called_once()

    def test_unconfirmed_version_creation_keeps_reservation(self):
        self.submit.side_effect = self.real_submit
        self.client.create_model_version.side_effect = TimeoutError
        with self.assertRaises(TimeoutError):
            self.call_cli()
        saved = dict(self.objects)
        with self.assertRaisesRegex(RuntimeError, 'registration is unresolved'):
            self.call_cli()
        self.assertEqual(self.objects, saved)
        self.client.create_run.assert_called_once()
        self.client.create_model_version.assert_called_once()
        self.client.log_artifacts.assert_called_once()
        self.client.set_registered_model_alias.assert_not_called()

    def test_failed_status_update_does_not_hide_authorization_failure(self):
        self.client.log_artifacts.side_effect = PermissionError
        self.client.set_terminated.side_effect = TimeoutError
        with self.assertRaises(PermissionError):
            self.call_cli()
        self.submit.assert_not_called()

    def test_registration_retry_checks_both_failures(self):
        import sys
        from ml.retraining.retry_policy import run_registration_task

        class Stop(Exception):
            pass

        worker = SimpleNamespace(register_candidate=lambda *_: self.call_cli())
        timeout = self.ClientError({'Error': {'Code': 'RequestTimeout'}}, 'PutObject')
        for upload, cleanup, expected in ((timeout, PermissionError, Stop),
                                          (TimeoutError, PermissionError, Stop),
                                          (PermissionError, TimeoutError, Stop),
                                          (TimeoutError, TimeoutError, TimeoutError)):
            self.client.log_artifacts.side_effect = upload
            self.client.set_terminated.side_effect = cleanup
            with self.subTest(upload=upload, cleanup=cleanup), patch.dict(
                    sys.modules, {'airflow.sdk.exceptions': SimpleNamespace(AirflowFailException=Stop)}):
                with self.assertRaises(expected):
                    run_registration_task(worker, {}, 'candidate')
        self.submit.assert_not_called()
        self.client.create_run.assert_called_once()
        self.client.set_registered_model_alias.assert_not_called()

    def test_recommendation_worker_retry_uses_same_run_and_metric_name(self):
        receipt = dict(self.receipt, deploy_version='rec-2026.12.04-1', metrics={'recall@10': .5})
        relation = dict(train_cutoff_at=receipt['train_cutoff_at'], data_cutoff_at='2019-10-21T00:00:00Z')
        self.version.tags = registry.tags_for('rec_model', receipt)
        self.client.log_artifacts.side_effect = [TimeoutError, None]
        self.stack.enter_context(patch.object(registry, 'training_files', side_effect=lambda *a, **kw: ({}, {})))
        self.stack.enter_context(patch.object(registry, 'read_trial'))
        self.stack.enter_context(patch.object(registry, 'probe_score', return_value=self.score))

        def register():
            return registry.register_trial(self.s3, 'unit-bucket', 'test', self.client, 'worker-experiment',
                                           'rec_model', self.folder, receipt, shared=True, relation=relation,
                                           relation_status=lambda value: value == relation)

        with self.assertRaises(TimeoutError):
            register()
        self.assertEqual(register()['models_uri'], 'models:/rec_recommendation/1')
        self.client.log_metric.assert_called_once_with('run', 'recall_at_10', .5)
        self.client.create_run.assert_called_once()
        self.submit.assert_called_once()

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
