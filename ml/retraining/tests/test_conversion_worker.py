"""Synthetic truth and saved synthetic weights only: fitting and external I/O are mocked."""
import json
import os
import shutil
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pyarrow as pa
import pyarrow.parquet as pq

from ml.conversion_model.data_prep.import_prediction_truth import import_truth
from ml.conversion_model.storage import digest, read_json, write_json
from ml.conversion_model.tests.test_october_training import fixture
from ml.conversion_model.tests import test_trial_registry as registry_fixtures
from ml.retraining import conversion_trial as trial
from ml.retraining.conversion_worker import ConversionWorker
from ml.retraining.recommendation_worker import ConfiguredWorker
from ml.retraining.steps import load_targets, run_inputs
from ml.retraining.tests.test_steps import purchase_report, quality, request


class ConversionWorkerTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.snapshot = self.root/'snapshot'
        self.samples = fixture(self.snapshot)
        self.targets = load_targets()
        self.period = ['2019-10-27T00:00:00Z', '2019-10-30T00:00:00Z']
        self.request = {**request('conversion_model'), 'replay_run_id':'october-synthetic',
                        'sample_version':'synthetic-october-v1', 'cutoff_utc':'2019-10-27T00:00:00Z',
                        'previous_cutoff_utc':None, 'evaluation_period_utc':self.period}
        metadata = self.snapshot/'snapshot.json'
        write_json(metadata, {**read_json(metadata), 'snapshot_id':self.request['snapshot_id'],
                              'delta_versions':self.request['delta_versions']})
        truth = [json.loads(line) for line in (self.snapshot/'truth.jsonl').read_text().splitlines()]
        visits = {r['session_id']:r for r in [json.loads(line) for line in (self.snapshot/'visits.jsonl').read_text().splitlines()]}
        self.labels, self.confirmations = self.root/'labels.parquet', self.root/'times.jsonl'
        self.confirmations.write_text(''.join(json.dumps({**row, 'fixture_only': False,
            'snapshot_id': self.request['snapshot_id']}) + '\n' for row in truth), encoding='utf-8')
        pq.write_table(pa.Table.from_pylist([
            {**{key:r[key] for key in ('source','replay_run_id','user_id','prediction_id','label')},
             'visit_id':r['session_id'], 'visit_closed_at':visits[r['session_id']]['ended_at_utc'],
             'status':'final', 'reason':None, 'fixture_only':False,
             'snapshot_id':self.request['snapshot_id']} for r in truth]), self.labels)
        imported = self.root/'imported.jsonl'
        import_truth(self.labels, self.request['replay_run_id'], imported, self.confirmations)
        shutil.copyfile(imported, self.snapshot/'truth.jsonl')
        # Reuse the existing registry's zero-coefficient synthetic fixture; never fit.
        synthetic = registry_fixtures.TestTrialRegistry()
        synthetic.setUp()
        self.addCleanup(synthetic.doCleanups)
        self.saved = self.root/'saved-synthetic.json'
        shutil.copyfile(synthetic.model_path, self.saved)
        self.saved_bytes = self.saved.read_bytes()
        tree, preprocessor, cart = self.root/'tree.txt', self.root/'preprocessor.json', self.root/'cart.json'
        tree.write_text('synthetic-placeholder-no-lightgbm-fitting')
        write_json(preprocessor, {})
        write_json(cart, {'cart_rates_without_with':[.01,.9]})
        baseline = {'current':{'model':str(self.saved)}, 'lightgbm':{'model':str(tree),'preprocessor':str(preprocessor)},
                    'cart':{'rates':str(cart)}}
        self.spec = {'request':self.request, 'quality_audit':quality(), 'export_sha256':trial.snapshot_hashes(self.snapshot),
            'training':{'training_bps':{'logistic':200}, 'validation_bps':200,
                        'training_period_utc':['2019-10-01T00:00:00Z','2019-10-21T00:00:00Z'],
                        'validation_period_utc':['2019-10-21T00:00:00Z','2019-10-27T00:00:00Z']},
            'evaluation_period_utc':self.period, 'baseline_models':baseline,
            'baseline_sha256':{k:{role:digest(Path(p)) for role,p in value.items()} for k,value in baseline.items()},
            'publication':{'deploy_version':'conversion-2026.12.02-1','feature_version':'sequence-input-v1'}}
        self.spec_path = self.root/'run.json'
        write_json(self.spec_path, self.spec)
        self.context = run_inputs(self.request, quality(), self.targets)
        self.worker = self.make_worker()
        self.fit = self.enterContext(patch.object(trial, 'fit_logistic', side_effect=self.saved_fit))
        self.tree = self.enterContext(patch.object(trial, 'load_booster', return_value=object()))
        self.enterContext(patch.object(trial, 'predict_lightgbm', side_effect=lambda model, pre, rows:[.2]*len(rows)))

    def make_worker(self):
        return ConversionWorker(self.spec_path, self.snapshot, self.samples, self.root/'runs',
            spec_sha256=digest(self.spec_path), team_labels=self.labels, confirmations=self.confirmations,
            visit_close_basis='deadline')

    def saved_fit(self, train_x, train_y, valid_x, valid_y, path, **kwargs):
        path.write_bytes(self.saved_bytes)
        return json.loads(self.saved_bytes)

    def trained(self):
        selected = self.worker.training_input(self.context)
        return self.worker.train(self.context, selected, None)

    def eligible(self, candidate):
        result = purchase_report()
        result.update(run_id=self.context['run_id'], current_version=self.context['current_version'], candidate_version=candidate,
                      period_utc=self.period)
        result['decision'].update(evaluation_period_utc=self.period,
                                 model_versions={'current':self.context['current_version'],'candidate':candidate})
        return result

    def test_preflight_uses_truth_and_never_fits_or_scores(self):
        with patch.object(trial, 'compare', side_effect=AssertionError('No scoring during input check')):
            selected = self.worker.training_input(self.context)
        self.fit.assert_not_called()
        self.tree.assert_not_called()
        self.assertEqual(selected['prediction_truth_import']['replay_run_id'], 'october-synthetic')
        self.assertEqual(selected['code_version'], 'a'*40)
        root = self.worker.directory(self.context)[0]
        check = read_json(root/'input-check.json')
        self.assertFalse(check['trained'] or check['published'])
        self.assertEqual(check['usable_rows'], {'training':321,'validation':64,'evaluation':1})
        self.assertFalse((root/'candidate').exists())

    def split_evaluation(self):
        self.enterContext(patch.dict(os.environ, ML_RETRAINING_OUTPUT_ROOT=str(self.root),
                                     ML_CONVERSION_RUN_SPEC='', ML_RECOMMENDATION_INPUT_MANIFEST=''))
        monthly = self.root / 'monthly'
        shutil.copytree(self.snapshot, monthly)
        replay = self.request['replay_run_id']
        cutoff = self.request['cutoff_utc']
        meta = {**read_json(self.snapshot / 'snapshot.json'), 'source': 'replay', 'replay_run_id': replay,
                'sample': trial.load_samples(self.samples)[200].identity()}
        write_json(monthly / 'snapshot.json', {**meta, 'snapshot_id': 'month'})
        write_json(self.snapshot / 'snapshot.json', {**meta, 'complete_before_utc': cutoff})
        write_json(monthly / 'audit.json', {**quality(), 'run_id': replay, 'snapshot_id': 'month'})

        def pin_file(path):
            return {'path': str(path), 'sha256': digest(path)}

        def lines(path):
            return [json.loads(line) for line in path.read_bytes().splitlines()]

        def write(path, rows):
            path.write_bytes(b''.join(json.dumps(row).encode() + b'\n' for row in rows))

        for name, key in [('observations', 'event_time_utc'), ('visits', 'ended_at_utc'),
                          ('truth', 'confirmed_at_utc')]:
            path = self.snapshot / (name + '.jsonl')
            write(path, [row for row in lines(path) if trial.utc(row[key]) < trial.utc(cutoff)])
        ids = {row['prediction_id'] for row in lines(self.snapshot / 'truth.jsonl')}
        for path, reader, writer in [
            (self.labels, lambda f: pq.read_table(f).to_pylist(),
             lambda f, rows: pq.write_table(pa.Table.from_pylist(rows), f)),
            (self.confirmations, lines, write),
        ]:
            rows = reader(path)
            writer(monthly / path.name, [{**row, 'snapshot_id': 'month'} for row in rows])
            writer(path, [row for row in rows if row['prediction_id'] in ids])
        self.spec['export_sha256'] = trial.snapshot_hashes(self.snapshot)
        self.spec['evaluation_snapshot'] = {
            'snapshot': str(monthly), 'snapshot_id': 'month', 'export_sha256': trial.snapshot_hashes(monthly),
            'quality_audit': pin_file(monthly / 'audit.json'), 'team_labels': pin_file(monthly / self.labels.name),
            'confirmations': pin_file(monthly / self.confirmations.name)}
        write_json(self.spec_path, self.spec)
        self.worker = self.make_worker()
        return monthly

    def test_separate_evaluation_compares_using_monthly_actions_only(self):
        self.split_evaluation()
        _, prepared, selected, _ = self.worker.prepared(self.context)
        self.assertEqual(selected['evaluation_snapshot']['snapshot_id'], 'month')
        self.assertEqual(selected['snapshot_id'], self.request['snapshot_id'])
        self.assertEqual(trial.input_summary(prepared)['usable_rows'], {'training':321,'validation':64,'evaluation':1})
        prediction = prepared.evaluation[0]['event_id']
        self.assertNotIn(prediction, prepared.source.observations)
        self.assertIn(prediction, prepared.comparison_source.observations)
        self.fit.assert_not_called()
        candidate = self.trained()
        self.assertEqual(self.worker.compare(self.context, candidate)['decision']['model_versions']['candidate'], candidate)

    def test_cutoff_excludes_boundary_observation_action_visit_and_truth(self):
        self.split_evaluation()
        source = trial.TeamSnapshot.load(self.snapshot)
        cutoff = trial.utc(self.request['cutoff_utc'])
        for records, key in [(source.observations, 'event_time_utc'), (source.truth, 'confirmed_at_utc'),
                             (source.visits, 'ended_at_utc'), (source.visits, 'first_purchase_at_utc')]:
            with self.subTest(key=key), patch.dict(next(iter(records.values())), {key: cutoff.isoformat()}):
                with self.assertRaisesRegex(ValueError, 'at or after cutoff'):
                    trial._check_cutoff_source(source, cutoff, self.request['replay_run_id'])
        row = next(iter(source.observations.values()))
        with patch.dict(row['actions'][0], event_time_utc=cutoff.isoformat()):
            with self.assertRaisesRegex(ValueError, 'Action after'):
                trial._check_cutoff_source(source, cutoff, self.request['replay_run_id'])
        self.fit.assert_not_called()

    def test_monthly_evaluation_rejects_wrong_identity_and_audit(self):
        monthly = self.split_evaluation()
        def prepare():
            return trial.prepare(self.spec, self.snapshot, self.samples, self.targets,
                                 team_labels=self.labels, confirmations=self.confirmations)

        ref = self.spec['evaluation_snapshot']
        meta = read_json(monthly / 'snapshot.json')
        for key, value in [('replay_run_id','wrong'), ('delta_versions',{'silver_behavior':0}), ('sample',{})]:
            with self.subTest(key=key):
                write_json(monthly / 'snapshot.json', {**meta, key:value})
                ref['export_sha256'] = trial.snapshot_hashes(monthly)
                with self.assertRaisesRegex(ValueError, 'Evaluation snapshot identity'):
                    prepare()
        write_json(monthly / 'snapshot.json', meta)
        ref['export_sha256'] = trial.snapshot_hashes(monthly)
        audit = monthly / 'audit.json'
        write_json(audit, {**read_json(audit), 'downstream_allowed':False})
        ref['quality_audit']['sha256'] = digest(audit)
        with self.assertRaisesRegex(ValueError, 'Quality audit'):
            prepare()
        with patch.dict(self.spec, evaluation_snapshot=None), self.assertRaisesRegex(ValueError, 'Incomplete'):
            prepare()
        with patch.dict(self.spec, evaluation_period_utc=self.spec['training']['training_period_utc']):
            with self.assertRaisesRegex(ValueError, 'pinned evaluation period'):
                prepare()
        with patch.dict(self.spec, export_sha256=trial.snapshot_hashes(monthly)):
            with self.assertRaisesRegex(ValueError, 'pinned snapshot'):
                prepare()
        self.fit.assert_not_called()

    def test_monthly_input_rechecked_after_prepare(self):
        monthly = self.split_evaluation()
        _, prepared, _, _ = self.worker.prepared(self.context)
        with patch.dict(prepared.spec['evaluation_snapshot'], snapshot_id='new'):
            with self.assertRaisesRegex(ValueError, 'Evaluation reference changed'):
                trial.verify_inputs(prepared)
        for name in ['truth.jsonl', 'audit.json', self.confirmations.name, self.labels.name]:
            with self.subTest(name=name):
                path = monthly / name
                original = path.read_bytes()
                path.write_bytes(original + b' ')
                with self.assertRaisesRegex(ValueError, 'changed'):
                    trial.verify_inputs(prepared)
                path.write_bytes(original)
        self.fit.assert_not_called()

    def test_train_and_compare_are_separate_and_retry_reuses_saved_files(self):
        with patch.object(trial, 'compare', wraps=trial.compare) as comparison:
            candidate = self.trained()
            comparison.assert_not_called()
            self.assertEqual(self.trained(), candidate)
            self.assertEqual(self.fit.call_count, 1)
            first = self.worker.compare(self.context, candidate)
            self.assertEqual(self.worker.compare(self.context, candidate), first)
            self.assertEqual(comparison.call_count, 1)
        self.assertEqual(first['decision']['model_versions'], {'current':self.context['current_version'],'candidate':candidate})
        self.assertEqual(self.worker.decision(self.context, candidate, first), 'defer')
        root, training = self.worker.identity(self.context, candidate)
        self.assertEqual(training['training_code']['git_commit'], 'a'*40)
        self.assertEqual((root/'candidate/logistic.json').read_bytes(), self.saved_bytes)
        self.assertEqual(self.saved.read_bytes(), self.saved_bytes)
        with self.assertRaisesRegex(ValueError, 'eligible'):
            self.worker.registration_inputs(self.context, candidate)
        self.assertFalse((root/'registration-inputs.json').exists())

    def test_completed_candidate_publication_survives_response_loss_without_refit(self):
        selected = self.worker.training_input(self.context)
        with patch.object(self.worker,'identity',side_effect=RuntimeError('lost response after atomic publication')):
            with self.assertRaisesRegex(RuntimeError,'lost response'):
                self.worker.train(self.context,selected,None)
        candidate = self.worker.train(self.context,selected,None)
        self.assertEqual(self.fit.call_count,1)
        root, _ = self.worker.identity(self.context,candidate)
        self.assertTrue((root/'candidate/files.json').is_file())

    def test_comparison_retry_binds_current_evaluation_and_candidate_hashes(self):
        candidate = self.trained()
        self.worker.compare(self.context, candidate)
        root, prepared, _, _ = self.worker.prepared(self.context)
        path = root/'comparison.json'
        original = read_json(path)
        self.assertEqual(original['evaluation_rows_sha256'], trial.rows_hash(prepared.evaluation))
        self.assertEqual(original['candidate_model_sha256'], digest(root/'candidate/logistic.json'))
        for field in ('evaluation_rows_sha256', 'candidate_model_sha256'):
            for value in ('0'*64, None):
                changed = deepcopy(original)
                if value is None:
                    changed.pop(field)
                else:
                    changed[field] = value
                write_json(path, changed)
                with self.subTest(field=field, value=value), patch.object(trial, 'compare') as scoring:
                    with self.assertRaisesRegex(ValueError, 'Comparison inputs'):
                        self.worker.compare(self.context, candidate)
                    scoring.assert_not_called()
        write_json(path, original)
        self.assertEqual(self.worker.compare(self.context, candidate), original['report'])

    def test_comparison_retry_rejects_current_evaluation_values_changed_in_memory(self):
        candidate = self.trained()
        self.worker.compare(self.context, candidate)
        original_prepared = self.worker.prepared
        def changed_input(context):
            root, prepared, selected, fixed = original_prepared(context)
            prepared.evaluation = deepcopy(prepared.evaluation)
            prepared.evaluation[0]['price'] += 1
            return root, prepared, selected, fixed
        with patch.object(self.worker, 'prepared', side_effect=changed_input), \
                patch.object(trial, 'compare') as scoring:
            with self.assertRaisesRegex(ValueError, 'Comparison inputs'):
                self.worker.compare(self.context, candidate)
            scoring.assert_not_called()

    def test_comparison_retry_rejects_changed_candidate_even_with_a_saved_report(self):
        candidate = self.trained()
        self.worker.compare(self.context, candidate)
        root, _ = self.worker.identity(self.context, candidate)
        path = root/'candidate/logistic.json'
        original = path.read_bytes()
        path.write_bytes(original + b'\n')
        with patch.object(trial, 'compare') as scoring:
            with self.assertRaisesRegex(ValueError, 'Candidate files'):
                self.worker.compare(self.context, candidate)
            scoring.assert_not_called()
        path.write_bytes(original)
        self.worker.compare(self.context, candidate)

    def test_completed_comparison_publication_survives_response_loss_without_rescoring(self):
        candidate = self.trained()
        from ml.retraining.conversion_worker import pin
        def lose_response(path,value):
            result = pin(path,value)
            if path.name == 'comparison.json':
                raise RuntimeError('lost comparison response')
            return result
        with patch.object(trial,'compare',wraps=trial.compare) as scoring:
            with patch('ml.retraining.conversion_worker.pin',side_effect=lose_response):
                with self.assertRaisesRegex(RuntimeError,'lost comparison'):
                    self.worker.compare(self.context,candidate)
            self.assertEqual(self.worker.compare(self.context,candidate)['candidate_version'],candidate)
            self.assertEqual(scoring.call_count,1)
        self.assertEqual(self.fit.call_count,1)

    def test_context_code_and_invalid_run_are_rejected_before_fitting(self):
        for key,value in [('snapshot_id','other'),('sample_version','other'),('code_version','short'),('run_id','../escape')]:
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.worker.training_input({**self.context,key:value})
        self.fit.assert_not_called()
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT':'b'*40}), self.assertRaisesRegex(ValueError,'Git commit'):
            self.worker.training_input(self.context)

    def test_changed_snapshot_and_truth_and_sample_are_rejected(self):
        self.worker.training_input(self.context)
        for path in [self.labels, self.confirmations, self.snapshot/'truth.jsonl', self.snapshot/'users.txt']:
            original = path.read_bytes()
            path.write_bytes(original+b'\n')
            try:
                with self.subTest(file=path.name), self.assertRaises((ValueError, OSError)):
                    self.worker.training_input(self.context)
            finally:
                path.write_bytes(original)
        self.fit.assert_not_called()

    def test_changed_spec_baseline_or_selection_cannot_train(self):
        selected = self.worker.training_input(self.context)
        with self.assertRaisesRegex(ValueError,'selection'):
            self.worker.train(self.context, {**selected,'sample_bps':10000}, None)
        self.saved.write_bytes(self.saved_bytes+b'\n')
        with self.assertRaisesRegex(ValueError,'Baseline'):
            self.worker.train(self.context, selected, None)
        self.saved.write_bytes(self.saved_bytes)
        write_json(self.spec_path, {**self.spec,'publication':{**self.spec['publication'],'deploy_version':'conversion-2026.12.02-2'}})
        with self.assertRaisesRegex(ValueError,'spec changed'):
            self.worker.training_input(self.context)
        self.fit.assert_not_called()

    def test_modified_candidate_and_comparison_fail_closed(self):
        candidate = self.trained()
        root, _ = self.worker.identity(self.context, candidate)
        model = root/'candidate/logistic.json'
        original = model.read_bytes()
        model.write_bytes(original+b'\n')
        with self.assertRaisesRegex(ValueError,'Candidate files'):
            self.worker.compare(self.context, candidate)
        model.write_bytes(original)
        self.worker.compare(self.context, candidate)
        report = root/'comparison.json'
        report.write_bytes(report.read_bytes()+b'\n')
        with self.assertRaisesRegex(ValueError,'Comparison file'):
            self.worker.compare(self.context, candidate)

    def test_existing_trial_registration_contract_and_mock_external_call(self):
        candidate = self.trained()
        with patch.object(self.worker,'compare',return_value=self.eligible(candidate)):
            folder, receipt = self.worker.registration_inputs(self.context, candidate)
            self.assertEqual(receipt['code_version'], self.context['code_version'])
            self.assertEqual(receipt['model_sha256'], digest(folder/'logistic.json'))
            self.assertLess(receipt['train_cutoff_at'], self.context['cutoff_utc'])
            mlflow = SimpleNamespace(set_tracking_uri=Mock(),set_registry_uri=Mock(),MlflowClient=Mock())
            boto = SimpleNamespace(client=Mock())
            env = {'MLFLOW_TRACKING_URI':'http://synthetic.invalid','MODEL_BUCKET':'synthetic','MLFLOW_EXPERIMENT_ID':'1'}
            outcome = {'conversion_model_version':candidate,'production_before':'1','production_after':'1'}
            with patch.dict(sys.modules, {'mlflow':mlflow,'boto3':boto}), patch.dict(os.environ,env), \
                    patch('ml.trial_registry.register_trial',return_value=outcome) as register:
                self.worker.register_candidate(self.context,candidate)
                self.assertTrue(register.call_args.kwargs['shared'])
                self.assertEqual(register.call_args.args[5], 'conversion_model')
        root = self.worker.directory(self.context)[0]
        self.assertEqual(read_json(root/'registration-result.json'),outcome)

    def test_performance_failures_keep_or_defer_and_never_reach_registration(self):
        from ml.conversion_model.evaluation.candidate_decision import decision_record
        candidate = self.trained()
        cases = [('ap_gain', 'keep'), ('brier', 'keep'), ('uncertainty', 'defer'),
                 ('too_few_labels', 'defer'), ('missing_day', 'defer')]
        for case, expected in cases:
            report = self.eligible(candidate)
            group = report['evaluation']['all']
            interval = report['decision']['candidate_minus_current_intervals']
            days = 3
            if case == 'ap_gain':
                group['models']['candidate']['average_precision'] = .205
            elif case == 'brier':
                group['models']['candidate']['brier_score'] = .101
            elif case == 'uncertainty':
                interval['average_precision_delta_ci95'] = [0, .035]
            elif case == 'too_few_labels':
                group['purchase_visits'] = 99
            else:
                days = 2
            report['decision'] = {**decision_record(group, interval, current_key='current', candidate_key='candidate',
                model_versions={'current':self.context['current_version'], 'candidate':candidate},
                evaluation_period_utc=self.period, thresholds=self.targets['T-RET-04'],
                minimum_visits_per_label=self.targets['T-RET-02']['conversion_sessions_per_label']),
                'evaluation_days_with_data':days}
            with self.subTest(case=case), patch.object(self.worker, 'compare', return_value=report), \
                    patch('ml.trial_registry.register_trial') as register:
                self.assertEqual(self.worker.decision(self.context, candidate, report), expected)
                with self.assertRaisesRegex(ValueError, 'Only an eligible'):
                    self.worker.register_candidate(self.context, candidate)
                register.assert_not_called()
        self.assertFalse((self.worker.directory(self.context)[0]/'registration-inputs.json').exists())

    def test_changed_production_in_registration_is_not_accepted(self):
        candidate = self.trained()
        mlflow = SimpleNamespace(set_tracking_uri=Mock(),set_registry_uri=Mock(),MlflowClient=Mock())
        env = {'MLFLOW_TRACKING_URI':'http://synthetic.invalid','MODEL_BUCKET':'synthetic','MLFLOW_EXPERIMENT_ID':'1'}
        with patch.object(self.worker,'compare',return_value=self.eligible(candidate)), \
                patch.dict(sys.modules, {'mlflow':mlflow,'boto3':SimpleNamespace(client=Mock())}), \
                patch.dict(os.environ,env), patch('ml.trial_registry.register_trial',return_value={
                    'conversion_model_version':candidate,'production_before':'1','production_after':'2'}):
            with self.assertRaisesRegex(ValueError,'changed production'):
                self.worker.register_candidate(self.context,candidate)
        self.assertFalse((self.worker.directory(self.context)[0]/'registration-result.json').exists())

    def test_missing_or_mismatching_service_evidence_defers(self):
        candidate = self.trained()
        self.assertFalse(self.worker.serving_validation_passed(self.context,candidate))
        probe = Mock()
        self.worker.validation = probe
        probe.live_feature_version.return_value = 'different-definition'
        self.assertFalse(self.worker.serving_validation_passed(self.context,candidate))
        probe.serving_validation_passed.assert_not_called()
        root = self.worker.directory(self.context)[0]
        write_json(root/'registration-result.json', {'conversion_model_version':candidate})
        probe.live_feature_version.return_value = 'sequence-input-v1'
        probe.serving_validation_passed.return_value = True
        with patch('mlops.model_versions.configured_publisher') as configured:
            configured.return_value.current.return_value = {'conversion_model_version':self.context['current_version'],
                                                             'settings':{'input_version':'sequence-input-v1'}}
            self.assertTrue(self.worker.serving_validation_passed(self.context,candidate))
            configured.return_value.current.return_value['conversion_model_version'] = 'other-version'
            self.assertFalse(self.worker.serving_validation_passed(self.context,candidate))

    def test_common_factory_is_lazy_and_routes_purchase_only(self):
        configured = ConfiguredWorker('unused',str(self.root/'runs'),'ml.retraining.conversion_worker:create_worker')
        with patch('ml.retraining.recommendation_worker.factory',return_value=self.worker) as factory:
            factory.assert_not_called()
            selected = configured.training_input(self.context)
            self.assertEqual(selected['sample_bps'],200)
            factory.assert_called_once_with('ml.retraining.conversion_worker:create_worker')
        self.fit.assert_not_called()

    def test_environment_factory_binds_the_real_preflight_without_external_calls(self):
        env = {'ML_CONVERSION_RUN_SPEC':str(self.spec_path), 'ML_CONVERSION_SPEC_SHA256':digest(self.spec_path),
               'ML_CONVERSION_SNAPSHOT':str(self.snapshot), 'ML_CONVERSION_SAMPLES':str(self.samples),
               'ML_CONVERSION_TEAM_LABELS':str(self.labels), 'ML_CONVERSION_CONFIRMATIONS':str(self.confirmations),
               'ML_CONVERSION_VISIT_CLOSE_BASIS':'deadline', 'ML_RETRAINING_OUTPUT_ROOT':str(self.root/'runs')}
        configured = ConfiguredWorker('unused',env['ML_RETRAINING_OUTPUT_ROOT'],
                                      'ml.retraining.conversion_worker:create_worker')
        with patch.dict(os.environ,env):
            self.assertEqual(configured.training_input(self.context)['sample_bps'],200)
        self.fit.assert_not_called()

    def test_quality_failure_stops_before_training_input_can_proceed(self):
        self.spec['quality_audit']['status'] = 'fail'
        write_json(self.spec_path,self.spec)
        self.worker = self.make_worker()
        with self.assertRaisesRegex(ValueError,'Quality audit'):
            self.worker.training_input(self.context)
        self.fit.assert_not_called()

    def test_standalone_execute_reuses_extracted_stages_without_real_fitting(self):
        result = trial.execute(self.spec,self.snapshot,self.samples,self.root/'standalone',self.targets,
                               team_labels=self.labels,confirmations=self.confirmations)
        self.assertEqual(result['decision'],'defer')
        self.assertFalse(result['published'])
        self.assertEqual(self.fit.call_count,1)
        self.assertEqual(self.saved.read_bytes(),self.saved_bytes)


if __name__ == '__main__':
    unittest.main()
