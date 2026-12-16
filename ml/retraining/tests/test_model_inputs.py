"""One unchanged common request, two real ML preflight adapters; no fitting or external I/O."""

import ast
import importlib.util
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ml.conversion_model.storage import digest, read_json, write_json
from ml.retraining import conversion_trial as trial
from ml.retraining.airflow_tasks import add_model_tasks
from ml.retraining.conversion_worker import ConversionWorker
from ml.retraining.frozen_input import input_binding, source_context
from ml.retraining.model_inputs import model_run_inputs, verify_model_context
from ml.retraining.recommendation_inputs import FrozenRecommendationInputs
from ml.retraining.recommendation_worker import RecommendationWorker
from ml.retraining.steps import load_targets, utc, validate_training_input
from ml.retraining.tests import test_parquet_purchase as fixtures


class CommonModelInputTests(unittest.TestCase):
    def setUp(self):
        case = fixtures.ParquetPurchaseTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.fixture, self.root, self.targets = case, case.root, load_targets()
        # Reuse verified file/truth fixtures; never relabel an API log or train a model.
        self.purchase = deepcopy(case.spec)
        self.source = self.purchase['request']['frozen_input']['request']
        outer = case.worker.training_input(case.context)
        actual = outer['frozen_source']
        selected = {key: actual[key] for key in ('sample_bps', 'sample_version', 'last_training_event_utc')}
        selected['sample_user_list_sha256'] = outer['sample_user_list_sha256']
        selected.update(input_binding(self.source))
        self.rec = {
            'binding': {key: self.source[key] for key in ('snapshot_id', 'input_format', 'source_files',
                       'quality_receipt', 'sample_version', 'cutoff_utc', 'current_version')},
            'sample_manifest': {'path': str(case.case.samples), 'sha256': digest(case.case.samples)},
            'selection': selected,
            'publication': {'deploy_version': 'rec-2026.12.09-1', 'feature_version': 'fixture-inputs',
                            'policy': {'recommendation_limit': 10}},
            'validation_start_utc': self.fixture.source_spec['validation_period_utc'][0],
            'evaluation_period_utc': self.source['evaluation_period_utc']}
        self.add_recommendation_rows()
        self.rec_path = self.root/'recommendation-inputs.json'
        write_json(self.rec_path, self.rec)
        self.common = {key: deepcopy(value) for key, value in self.purchase['request'].items()
                       if key not in ('frozen_input', 'model', 'current_version', 'evaluation_period_utc', 'code_version')}
        self.common.update({key: deepcopy(self.fixture.source_spec[key]) for key in
                            ('training_period_utc', 'validation_period_utc')})
        self.common['models'] = {model: {key: self.purchase['request'][key] for key in
                                        ('current_version', 'evaluation_period_utc', 'code_version')}
                                 for model in ('conversion_model', 'rec_model')}
        self.audit = deepcopy(self.purchase['quality_audit'])
        self.env = {'ML_CONVERSION_RUN_SPEC': str(case.case.spec_path),
                    'ML_CONVERSION_SPEC_SHA256': digest(case.case.spec_path),
                    'ML_RECOMMENDATION_INPUT_MANIFEST': str(self.rec_path),
                    'ML_RECOMMENDATION_INPUT_SHA256': digest(self.rec_path)}
        self.enterContext(patch.dict(os.environ, self.env))
        self.enterContext(patch.object(trial, 'train_candidate', side_effect=AssertionError('No training')))
        self.enterContext(patch.object(trial, 'compare', side_effect=AssertionError('No scoring')))
        self.protected = {p: p.read_bytes() for p in
                          (case.case.saved, case.case.labels, case.case.confirmations,
                           case.folder/'training.parquet', case.folder/'validation.parquet', case.folder/'evaluation.parquet')}

    def add_recommendation_rows(self):
        """The common prepare fixture must include actual rankable input records."""
        from reco.team_replay import load_policy
        # This routing fixture keeps the two ML adapters' synthetic sources separate.
        # The recommendation runtime requires canonical numeric IDs.
        users = self.root/'rec-users.txt'
        users.write_text('1\n2\n', encoding='utf-8', newline='\n')
        sample = self.root/'rec-sample.json'
        user_sha = sha256(users.read_bytes()).hexdigest()
        write_json(sample, {'version': self.source['sample_version'], 'tiers': [{
            'basis_points': 200, 'users_file': users.name, 'users': 2, 'user_list_sha256': user_sha}]})
        self.rec['sample_manifest'] = {'path': str(sample), 'sha256': digest(sample)}
        self.rec['selection']['sample_user_list_sha256'] = user_sha
        user = '1'
        split = utc(self.rec['validation_start_utc']).timestamp()
        def iso(ts):
            return datetime.fromtimestamp(ts, timezone.utc).isoformat()
        events, requests = [], []
        def event(name, product, action, ts, session):
            return {'event_id': name, 'source_file': 'fixture.parquet', 'source_row': len(events),
                    'event_time_utc': iso(ts), 'user_id': user, 'product_id': str(product),
                    'event_type': action, 'session_id': session, 'raw_session_id': session,
                    'category_code': None, 'category_id': None, 'brand': None, 'price': float(product)}
        for index, product in enumerate((10, 20, 30, 40)):
            events.append(event('seed-' + str(index), product, 'view', split - 1000 + index, 'seed'))
        for part, ts, target in (('training', split - 500, 20), ('validation', split + 500, 30)):
            action = event('cart-' + part, 10, 'cart', ts, part)
            events.append(action)
            requests.append({'request_id': 'request-' + part, 'event_id': action['event_id'],
                'session_id': part, 'user_id': user, 'split': part, 'visible_event_count': len(events),
                'read_at_utc': iso(ts), 'truth_final_at_utc': iso(ts + 2), 'eligible_purchase_ids': [str(target)],
                'last_raw_session_event_utc': iso(ts + 1), 'browser_purchase_ids': [], 'retriever_version': 'historical'})
            events.append(event('buy-' + part, target, 'purchase', ts + 1, part))
        for key, rows in (('events', events), ('requests', requests)):
            path = self.root/('rec-' + key + '.jsonl')
            path.write_text(''.join(json.dumps(row) + '\n' for row in rows), encoding='utf-8', newline='\n')
            self.rec[key] = {'path': str(path), 'sha256': digest(path)}
        neighbors = self.root/'rec-neighbors.json'
        write_json(neighbors, {'10': [[20, .9], [30, .6], [40, .3]]})
        self.rec.update(interest_batches=[], relations={'historical': {
            'neighbors': {'path': str(neighbors), 'sha256': digest(neighbors)},
            'ready_at_utc': iso(split - 2000), 'data_cutoff_utc': iso(split - 2001)}})
        self.rec['publication']['policy'] = load_policy()
        self.rec['selection']['last_training_event_utc'] = requests[0]['last_raw_session_event_utc']

    def projected(self, model, common=None):
        # Execute the actual infra function body, without changing or importing Airflow.
        package = importlib.util.find_spec('mlops')
        path = next(Path(root)/'retraining_dag.py' for root in package.submodule_search_locations
                    if (Path(root)/'retraining_dag.py').is_file())
        tree = ast.parse(path.read_text(encoding='utf-8'))
        function = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'model_request')
        function.decorator_list = []
        ns = {}
        exec(compile(ast.fix_missing_locations(ast.Module(body=[function], type_ignores=[])), str(path), 'exec'), ns)
        return ns['model_request'](self.common if common is None else common, model)

    def contexts(self):
        return {model: model_run_inputs(self.projected(model), self.audit, self.targets)
                for model in ('conversion_model', 'rec_model')}

    def test_both_models_share_execution_and_audit_but_keep_their_original_sources(self):
        before = deepcopy(self.common)
        contexts = self.contexts()
        for model, context in contexts.items():
            verify_model_context(context)
            for key in ('run_id', 'replay_run_id', 'snapshot_id', 'delta_versions', 'cutoff_utc', 'sample_version'):
                self.assertEqual(context[key], before[key])
            self.assertEqual(context['ml_input_binding']['common_audit'], self.audit)
            self.assertEqual(source_context(context)['snapshot_id'], self.source['snapshot_id'])
        self.assertEqual(source_context(contexts['conversion_model'])['replay_run_id'], 'provided-month')
        self.assertNotIn('replay_run_id', source_context(contexts['rec_model']))
        self.assertEqual(contexts['rec_model']['evaluation_mode'], 'fixed_official')
        self.assertEqual(contexts['rec_model']['fixed_input_sha256'], digest(self.rec_path))
        self.assertEqual(self.common, before)

    def test_actual_ML_gate_and_prepare_callbacks_accept_both_models_without_training(self):
        for model in ('conversion_model', 'rec_model'):
            functions = {}
            def task(fn=None, **options):
                def decorate(fn):
                    functions[fn.__name__] = fn
                    return lambda *args, **kw: SimpleNamespace(task_id=fn.__name__)
                return decorate(fn) if fn is not None else decorate
            sdk = SimpleNamespace(task=task, task_group=lambda **kw: lambda fn: fn,
                                  get_current_context=lambda: {'dag': SimpleNamespace(max_active_runs=1)})
            if model == 'conversion_model':
                worker = ConversionWorker(self.fixture.case.spec_path, self.fixture.folder, self.fixture.case.samples,
                                          self.root/'common-runs', spec_sha256=self.env['ML_CONVERSION_SPEC_SHA256'])
            else:
                inputs = FrozenRecommendationInputs(self.rec_path, digest(self.rec_path), self.root/'common-runs')
                worker = RecommendationWorker(inputs, self.root/'common-runs')
            worker.train = Mock(side_effect=AssertionError('No fitting'))
            worker.register_candidate = Mock(side_effect=AssertionError('No registration'))
            claim = Mock()
            with patch.dict(sys.modules, {'airflow.sdk': sdk}):
                add_model_tasks(model, self.projected(model), self.audit, self.targets, worker, claim_cutoff=claim)
            context = functions['gate'](self.projected(model), self.audit, self.targets)
            selected = functions['prepare'](context)
            self.assertEqual(selected['snapshot_id'], self.common['snapshot_id'])
            self.assertEqual(selected['delta_versions'], self.common['delta_versions'])
            validate_training_input(context, selected)
            claim.assert_called_once()
            worker.train.assert_not_called()
            worker.register_candidate.assert_not_called()
        for path, raw in self.protected.items():
            self.assertEqual(path.read_bytes(), raw)
        self.assertFalse(list((self.root/'common-runs').rglob('candidate')))

    def test_bad_common_audit_stops_both_models_before_model_preparation(self):
        for model in ('conversion_model', 'rec_model'):
            for change in ({'snapshot_id': 'wrong'}, {'run_id': 'wrong'}, {'status': 'fail'},
                           {'delta_versions': {'silver_behavior': 222}}):
                with self.subTest(model=model, change=change), self.assertRaises(ValueError):
                    model_run_inputs(self.projected(model), {**self.audit, **change}, self.targets)

    def official_common_request(self):
        """Use the file receipt as the common source; keep truth provenance nested."""
        from ml.retraining.parquet_quality import gate_audit
        common = {key: deepcopy(value) for key, value in self.source.items()
                  if key not in ('model', 'current_version', 'code_version', 'replay_run_id')}
        common.update(run_id=self.common['run_id'], models=deepcopy(self.common['models']))
        request = self.projected('conversion_model', common)
        self.purchase['request'] = {**request, 'frozen_input': self.purchase['request']['frozen_input']}
        self.purchase['quality_audit'] = gate_audit(request)
        write_json(self.fixture.case.spec_path, self.purchase)
        self.env['ML_CONVERSION_SPEC_SHA256'] = digest(self.fixture.case.spec_path)
        os.environ['ML_CONVERSION_SPEC_SHA256'] = self.env['ML_CONVERSION_SPEC_SHA256']
        return common, gate_audit(common)

    def test_official_common_request_reaches_both_workers_without_fake_delta_or_replay_id(self):
        common, audit = self.official_common_request()
        before = deepcopy(common)
        for model in ('conversion_model', 'rec_model'):
            context = model_run_inputs(self.projected(model, common), audit, self.targets)
            if model == 'conversion_model':
                worker = ConversionWorker(self.fixture.case.spec_path, self.fixture.folder, self.fixture.case.samples,
                    self.root/'official-common', spec_sha256=self.env['ML_CONVERSION_SPEC_SHA256'])
            else:
                inputs = FrozenRecommendationInputs(self.rec_path, digest(self.rec_path), self.root/'official-common')
                worker = RecommendationWorker(inputs, self.root/'official-common')
            selected = worker.training_input(context)
            validate_training_input(context, selected)
            self.assertNotIn('delta_versions', selected)
            self.assertNotIn('replay_run_id', selected)
            self.assertEqual(selected['source_files'], self.source['source_files'])
            if model == 'conversion_model':
                self.assertEqual(selected['frozen_source']['replay_run_id'], 'provided-month')
                result = read_json(worker.directory(context)[0]/'input-check.json')
                self.assertTrue(result['worker_quality_gate_checked'] and result['ready_for_worker'])
                self.assertEqual(result['check_scope'], 'ml_worker_input_only')
                self.assertFalse(result['trained'] or result['published'])
        self.assertEqual(common, before)
        for path, raw in self.protected.items():
            self.assertEqual(path.read_bytes(), raw)

    def test_missing_original_truth_replay_id_is_not_filled_from_the_common_run(self):
        common, audit = self.official_common_request()
        self.purchase['request']['frozen_input']['request'].pop('replay_run_id')
        write_json(self.fixture.case.spec_path, self.purchase)
        os.environ['ML_CONVERSION_SPEC_SHA256'] = digest(self.fixture.case.spec_path)
        with self.assertRaisesRegex(ValueError, 'original truth replay_run_id'):
            model_run_inputs(self.projected('conversion_model', common), audit, self.targets)

    def test_failed_worker_input_does_not_emit_a_ready_result(self):
        common, audit = self.official_common_request()
        context = model_run_inputs(self.projected('conversion_model', common), audit, self.targets)
        # This is only the test's temporary prepared file, never an official input.
        (self.fixture.folder/'training.parquet').write_bytes(b'changed temporary prepared input')
        output = self.root/'failed-common'
        worker = ConversionWorker(self.fixture.case.spec_path,self.fixture.folder,self.fixture.case.samples,output,
                                  spec_sha256=self.env['ML_CONVERSION_SPEC_SHA256'])
        with self.assertRaises(ValueError):
            worker.training_input(context)
        self.assertFalse((output/context['run_id']/'conversion_model'/'input-check.json').exists())

    def test_manifest_hash_or_execution_mismatch_is_not_silently_normalized(self):
        with patch.dict(os.environ, {'ML_CONVERSION_SPEC_SHA256': '0'*64}), self.assertRaises(ValueError):
            model_run_inputs(self.projected('conversion_model'), self.audit, self.targets)
        for key, value in [('run_id', 'other-run'), ('current_version', 'other-version'),
                           ('code_version', 'b'*40), ('cutoff_utc', '2019-10-28T00:00:00Z')]:
            request = {**self.projected('conversion_model'), key: value}
            audit = {**self.audit, 'run_id': request['run_id']}
            with self.subTest(key=key), self.assertRaises(ValueError):
                model_run_inputs(request, audit, self.targets)

    def test_retries_revalidate_the_exact_original_common_context(self):
        for context in self.contexts().values():
            for field, value in [('snapshot_id', 'wrong'), ('delta_versions', {'silver_behavior': 888}),
                                 ('fixed_input_sha256', '0'*64)]:
                changed = {**context, field: value}
                with self.subTest(model=context['model'], field=field), self.assertRaises(ValueError):
                    verify_model_context(changed)
        context = self.contexts()['rec_model']
        write_json(self.rec_path, {**self.rec, 'extra': 'changed'})
        with self.assertRaises(ValueError):
            verify_model_context(context)

    def test_recommendation_requires_all_periods_and_the_pinned_validation_boundary(self):
        request = self.projected('rec_model')
        for missing in ('training_period_utc', 'validation_period_utc', 'evaluation_period_utc'):
            changed = {key: value for key, value in request.items() if key != missing}
            with self.subTest(missing=missing), self.assertRaises((KeyError, ValueError)):
                model_run_inputs(changed, self.audit, self.targets)
        changed = {**request, 'validation_period_utc': ['2019-10-01T00:00:00Z', request['cutoff_utc']]}
        with self.assertRaises(ValueError):
            model_run_inputs(changed, self.audit, self.targets)
        with patch.dict(os.environ, {'ML_RECOMMENDATION_INPUT_SHA256': '0'*64}), self.assertRaises(ValueError):
            model_run_inputs(request, self.audit, self.targets)

    def test_shared_purchase_binding_is_rejected_instead_of_leaking_into_recommendation(self):
        for model in ('conversion_model', 'rec_model'):
            request = {**self.projected(model), 'frozen_input': self.purchase['request']['frozen_input']}
            with self.subTest(model=model), self.assertRaises(ValueError):
                model_run_inputs(request, self.audit, self.targets)


if __name__ == '__main__':
    unittest.main()
