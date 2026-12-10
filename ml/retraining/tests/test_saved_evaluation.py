"""Saved evaluation preserves training provenance and cannot publish or refit."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from ml.retraining import saved_evaluation as saved
from ml.retraining.evaluation_provenance import input_commit, saved_input_scope
from ml.retraining.recommendation_stages import write_json
from ml.retraining.steps import training_commit
from ml.retraining.tests import test_recommendation_inputs as fixtures


NEW = 'b' * 40
SOURCE = Path(__file__).resolve().parents[3]


class SavedEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.FrozenInputTests('runTest')
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        from ml.retraining.steps import load_targets
        self.case.context['targets'] = load_targets()
        self.prepare_plan()

    def prepare_plan(self):
        """Create local fixture artifacts with the same proof gates as a saved run."""
        stage, identity, export = self.case.train()
        self.origin = stage.directory.parent
        root = self.origin / 'rec_model'
        from ml.rec_model.lineage import input_code_receipt
        publication = deepcopy(self.case.spec['publication'])
        publication['feature_version'] = input_code_receipt()['input_code_version']
        for name, value in (
                ('request.json', self.case.context),
                ('selection.json', self.case.inputs._selected_input(self.case.context)),
                ('publication.json', publication),
                ('candidate-id.json', {'training_candidate_id': identity, 'deploy_version': publication['deploy_version']}),
                ('relation.json', {'retriever_version': json.loads((export / 'manifest.json').read_bytes())['retriever_version']})):
            write_json(root / name, value)
        self.plan = saved.make_plan(self.origin,
            {'path': str(self.case.inputs.path), 'sha256': self.case.inputs.checksum},
            root / 'evaluation-resume/attempt-2', saved.source_snapshot(SOURCE),
            model_sha256=saved.checksum(root / 'candidate/ranker.txt'),
            training_record_sha256=saved.checksum(root / 'candidate/training.json'))
        # A real checkout must use its actual committed source receipt. Only the
        # Git-free image fixture uses a controlled image commit; all byte checks stay real.
        code = (saved.code_receipt(SOURCE) if (SOURCE / '.git').exists() else
                {'format': saved.CODE_FORMAT, 'git_commit': NEW,
                 'files_sha256': self.plan['evaluation_sources']})
        self.evaluation_commit = code['git_commit']
        self.receipt = self.case.root / 'code.json'
        write_json(self.receipt, code)
        self.bound = saved.bind_code(self.plan, {'path': str(self.receipt), 'sha256': saved.checksum(self.receipt)})
        self.memory = {'cgroup_limit_bytes': 10 * 2**30, 'cgroup_peak_bytes': 2**20,
                       'process_peak_rss_bytes': 2**20, 'oom_kill_count': 0, 'errors': []}

    def test_strict_training_check_is_unchanged_and_scope_cannot_authorize_mutated_inputs(self):
        context = deepcopy(self.case.context)
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.evaluation_commit}):
            with self.assertRaisesRegex(ValueError, 'image Git commit'):
                training_commit(context)
            with self.assertRaisesRegex(ValueError, 'image Git commit'):
                input_commit(context)
            with saved_input_scope(context, self.evaluation_commit):
                self.assertEqual(input_commit(context), context['code_version'])
                with self.assertRaisesRegex(ValueError, 'image Git commit'):
                    training_commit(context)
                for field, value in (('run_id', 'wrong'), ('cutoff_utc', '2019-11-16T00:00:00Z'),
                                     ('model', 'conversion_model'), ('code_version', 'c' * 40)):
                    with self.subTest(field=field), self.assertRaisesRegex(ValueError, 'Historical input'):
                        input_commit({**context, field: value})
                with self.assertRaisesRegex(ValueError, 'nested'):
                    with saved_input_scope(context, self.evaluation_commit):
                        pass
            with self.assertRaisesRegex(ValueError, 'image Git commit'):
                input_commit(context)

    def test_execute_preserves_original_files_and_records_both_code_versions(self):
        original = {n: (self.origin / n).read_bytes() for n in self.plan['origin_files']}
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.evaluation_commit}), \
             patch('ml.retraining.resource_usage.snapshot', return_value=self.memory), \
             patch('ml.rec_model.ranking_training.fit_ranker', side_effect=AssertionError('refit forbidden')), \
             patch('reco.cf.fit', side_effect=AssertionError('relation refit forbidden')):
            report = saved.execute_saved(self.bound, SOURCE)
        self.assertEqual(report['candidate_version'], self.plan['deploy_version'])
        out = Path(self.plan['output_directory'])
        execution = json.loads((out / 'evaluation-execution.json').read_bytes())
        self.assertEqual(execution['training_code_version'], self.case.context['code_version'])
        self.assertEqual(execution['evaluation_code_version'], self.evaluation_commit)
        self.assertEqual(execution['outcome'], 'success')
        self.assertFalse(execution['registration'])
        self.assertFalse(execution['service_switch'])
        self.assertEqual(original, {n: (self.origin / n).read_bytes() for n in original})
        self.assertFalse((self.origin / 'rec_model/evaluation').exists())
        self.assertFalse((self.origin / 'rec_model/comparison.json').exists())

    def test_unbounded_or_unreadable_memory_stops_before_model_scoring(self):
        for memory in ({**self.memory, 'cgroup_limit_bytes': None},
                       {**self.memory, 'cgroup_limit_bytes': 0},
                       {**self.memory, 'errors': ['memory.max_unavailable']}):
            with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.evaluation_commit}), \
                 patch('ml.retraining.resource_usage.snapshot', return_value=memory), \
                 patch.object(saved, 'validate_spec', side_effect=AssertionError('heavy path forbidden')):
                with self.assertRaisesRegex(ValueError, 'finite container memory limit'):
                    saved.execute_saved(self.bound, SOURCE)
            self.assertFalse(Path(self.plan['output_directory']).exists())

    def test_missing_code_binding_wrong_image_and_changed_source_stop(self):
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.evaluation_commit}):
            with self.assertRaisesRegex(ValueError, 'committed evaluation code'):
                saved.execute_saved(self.plan, SOURCE)
            changed = deepcopy(self.bound)
            changed['evaluation_sources']['ml/retraining/steps.py'] = '0' * 64
            with self.assertRaisesRegex(ValueError, 'code bytes'):
                saved.execute_saved(changed, SOURCE)
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': 'c' * 40}):
            with self.assertRaisesRegex(ValueError, 'image Git commit'):
                saved.execute_saved(self.bound, SOURCE)

    def test_corrupt_model_request_selection_or_policy_cannot_be_normalized(self):
        for name in ('rec_model/candidate/ranker.txt', 'rec_model/request.json', 'rec_model/selection.json',
                     'rec_model/publication.json'):
            p = self.origin / name
            before = p.read_bytes()
            p.write_bytes(before + b' ')
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'artifact differs'):
                saved.validate_spec(self.plan, SOURCE)
            p.write_bytes(before)
        changed = deepcopy(self.plan)
        changed['bootstrap']['repeats'] = 20
        with self.assertRaisesRegex(ValueError, 'bootstrap'):
            saved.validate_spec(changed, SOURCE)

    def test_different_candidate_input_code_or_existing_output_is_rejected(self):
        changed = deepcopy(self.plan)
        changed['input_code_version'] = '0' * 64
        with self.assertRaisesRegex(ValueError, 'candidate-input code'):
            saved.validate_spec(changed, SOURCE)
        Path(self.plan['output_directory']).mkdir(parents=True)
        with self.assertRaisesRegex(ValueError, 'new evaluation-only output'):
            saved.validate_spec(self.plan, SOURCE)

    def test_scope_restores_strict_mode_after_a_failed_evaluation(self):
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.evaluation_commit}), \
             patch('ml.retraining.resource_usage.snapshot', return_value=self.memory), \
             patch.object(saved.RecommendationStages, 'compare', side_effect=ValueError('forced failure')):
            with self.assertRaisesRegex(ValueError, 'forced failure'):
                saved.execute_saved(self.bound, SOURCE)
            with self.assertRaisesRegex(ValueError, 'image Git commit'):
                input_commit(self.case.context)
        execution = json.loads((Path(self.plan['output_directory']) / 'evaluation-execution.json').read_bytes())
        self.assertEqual(execution['outcome'], 'failed')

    def test_check_is_read_only_and_reports_unbound_release_and_memory_separately(self):
        with patch('ml.retraining.resource_usage.snapshot', return_value={**self.memory,'cgroup_limit_bytes':None}), \
             patch.object(saved.RecommendationStages, 'compare', side_effect=AssertionError('no evaluation')):
            result = saved.check_resume(self.plan, SOURCE)
        self.assertFalse(result['code_receipt_bound'])
        self.assertFalse(result['memory_protection_ready'])
        self.assertFalse(result['ml_preflight_passed'])
        self.assertFalse(Path(self.plan['output_directory']).exists())
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.evaluation_commit}), \
             patch('ml.retraining.resource_usage.snapshot', return_value=self.memory), \
             patch.object(saved.RecommendationStages, 'compare', side_effect=AssertionError('no evaluation')):
            result = saved.check_resume(self.bound, SOURCE)
        self.assertTrue(result['full_input_gate_verified'])
        self.assertTrue(result['ml_preflight_passed'])
        self.assertFalse(Path(self.plan['output_directory']).exists())

    def test_existing_airflow_compare_callback_routes_saved_model_and_records_versions(self):
        from ml.retraining.airflow_tasks import add_model_tasks
        from ml.retraining.recommendation_worker import ConfiguredWorker
        from ml.retraining.tests.test_steps import quality
        functions = {}

        def task(fn=None, **_options):
            def decorate(fn):
                functions[fn.__name__] = fn
                return lambda *a, **kw: SimpleNamespace(task_id=fn.__name__)
            return decorate(fn) if fn else decorate

        ti = SimpleNamespace(dag_id='common_model_retraining',task_id='rec_model.compare',try_number=2)
        sdk = SimpleNamespace(task=task,task_group=lambda **kw:lambda f:f,
            get_current_context=lambda:{'run_id':self.case.context['run_id'],'ti':ti,'dag':SimpleNamespace(max_active_runs=1)})
        path = self.case.root / 'bound-plan.json'
        write_json(path,self.bound)
        env={'ML_RECOMMENDATION_EVALUATION_RESUME_SPEC':str(path),
             'ML_RECOMMENDATION_EVALUATION_RESUME_SHA256':saved.checksum(path),
             'ML_TRAINING_GIT_COMMIT':self.evaluation_commit,'ML_RETRAINING_OUTPUT_ROOT':str(self.origin.parent)}
        worker=ConfiguredWorker('ml.invalid:create_inputs',self.origin.parent)
        with patch.dict(os.environ,env),patch.dict(sys.modules,{'airflow.sdk':sdk}), \
             patch('ml.retraining.resource_usage.snapshot',return_value=self.memory):
            add_model_tasks('rec_model',self.case.context,quality(),self.case.context['targets'],worker)
            result=functions['compare'](self.case.context,self.plan['deploy_version'])
        self.assertEqual(result,{'decision':'defer','candidate':self.plan['deploy_version']})
        resources=list((self.origin/'rec_model/resources').glob('compare-*.json'))
        self.assertEqual(len(resources),1)
        record=json.loads(resources[0].read_bytes())
        self.assertEqual(record['code_version'],self.case.context['code_version'])
        self.assertEqual(record['metadata']['image_git_commit'],self.evaluation_commit)

    def test_actual_git_code_receipt_or_non_git_rejection(self):
        root=SOURCE
        if (root/'.git').exists():
            receipt=saved.code_receipt(root)
            self.assertEqual(receipt['files_sha256'],saved.source_snapshot(root))
            self.assertRegex(receipt['git_commit'],r'^[0-9a-f]{40,64}$')
            # Read the real committed archive, without editing or committing the checkout.
            changed = dict(receipt['files_sha256'])
            changed['ml/retraining/steps.py'] = '0' * 64
            with patch.object(saved, 'source_snapshot', return_value=changed):
                with self.assertRaisesRegex(ValueError, 'uncommitted or differs'):
                    saved.code_receipt(root)
            added = {**receipt['files_sha256'], 'ml/retraining/uncommitted_source.py': '0' * 64}
            with patch.object(saved, 'source_snapshot', return_value=added):
                with self.assertRaisesRegex(ValueError, 'uncommitted or differs'):
                    saved.code_receipt(root)
        else:
            with self.assertRaises(subprocess.CalledProcessError):
                saved.code_receipt(root)

    def test_check_cli_does_not_score_or_create_an_evaluation_folder(self):
        path=self.case.root/'check-plan.json'
        write_json(path,self.plan)
        env=dict(os.environ)
        env['PYTHONPATH']=os.pathsep.join(str(p) for p in sys.path if p)
        result=subprocess.run([sys.executable,'-B','-m','ml.retraining.saved_evaluation',
            'check','--spec',str(path),'--sha256',saved.checksum(path)],
            cwd=SOURCE,env=env,capture_output=True,text=True,encoding='utf-8',timeout=40)
        self.assertEqual(result.returncode,0,result.stderr)
        record=json.loads(result.stdout)
        self.assertFalse(record['evaluation_executed'])
        self.assertFalse(record['code_receipt_bound'])
        self.assertFalse(record['ml_preflight_passed'])
        self.assertFalse(Path(self.plan['output_directory']).exists())


class BoundHistoricalInputTests(unittest.TestCase):
    def common_case(self, *, nullable=False):
        from ml.retraining.tests import test_model_inputs
        from ml.retraining.model_inputs import model_run_inputs
        case = test_model_inputs.CommonModelInputTests('runTest')
        case.setUp()
        self.addCleanup(case.doCleanups)
        request = case.projected('rec_model')
        training = request['code_version']
        if nullable:
            request['code_version'] = None
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': training}):
            context = model_run_inputs(request, case.audit, case.targets)
        return case, context

    def test_actual_common_and_frozen_input_gates_keep_the_same_original_context(self):
        from ml.retraining.model_inputs import verify_model_context
        from ml.retraining.frozen_input import source_context
        from ml.retraining.recommendation_inputs import FrozenRecommendationInputs
        case, context = self.common_case()
        before = deepcopy(context)
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': NEW}), saved_input_scope(context, NEW):
            verify_model_context(context)
            original = source_context(context)
            inputs = FrozenRecommendationInputs(case.rec_path, saved.checksum(case.rec_path), case.root/'common-runs')
            inputs._selected_input(context)
            inputs.verify_inputs(context)
            self.assertEqual(original['code_version'], context['code_version'])
        self.assertEqual(context, before)

    def test_saved_null_common_request_passes_both_input_gates_without_changing_original(self):
        from ml.retraining.model_inputs import verify_model_context
        from ml.retraining.frozen_input import source_context
        case, context = self.common_case(nullable=True)
        before = deepcopy(context)
        common = context['ml_input_binding']['common_request']
        self.assertIsNone(common['code_version'])
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': NEW}), saved_input_scope(context, NEW):
            self.assertEqual(input_commit(common), context['code_version'])
            verify_model_context(context)
            original = source_context(context)
            inputs = case.rec_path
            from ml.retraining.recommendation_inputs import FrozenRecommendationInputs
            adapter = FrozenRecommendationInputs(inputs, saved.checksum(inputs), case.root/'common-runs')
            adapter._selected_input(context)
            adapter.verify_inputs(context)
            self.assertEqual(original['code_version'], context['code_version'])
        self.assertEqual(context, before)

    def test_only_exact_saved_null_and_its_resolved_context_are_authorized(self):
        from ml.retraining.steps import run_inputs
        case, context = self.common_case(nullable=True)
        common = context['ml_input_binding']['common_request']
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': NEW}), saved_input_scope(context, NEW):
            resolved = run_inputs(common, case.audit, context['targets'])
            self.assertEqual(input_commit(resolved), context['code_version'])
            changes = ({'run_id': 'other'}, {'snapshot_id': 'other'}, {'model': 'conversion_model'},
                {'code_version': 'c' * 40}, {'code_version': []},
                {'cutoff_utc': '2019-11-16T00:00:00Z'}, {'sample_version': 'other'},
                {'current_version': 'other'}, {'delta_versions': {'silver_behavior': 99}},
                {'evaluation_period_utc': ['2019-11-28T00:00:00Z', '2019-11-30T00:00:00Z']},
                {'targets': {**context['targets'], 'T-RET-06': {'max_active_runs': 2}}})
            for change in changes:
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'Historical input'):
                    input_commit({**common, **change})
            missing = {key: value for key, value in common.items() if key != 'code_version'}
            with self.assertRaisesRegex(ValueError, 'Historical input'):
                input_commit(missing)
            with self.assertRaisesRegex(ValueError, 'Historical input'):
                input_commit({**context, 'code_version': None})
            with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': 'c' * 40}):
                with self.assertRaisesRegex(ValueError, 'image Git commit'):
                    input_commit(common)
        # Outside the verified saved scope the original normal-image rule remains.
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': NEW}):
            self.assertEqual(input_commit(common), NEW)
            with self.assertRaisesRegex(ValueError, 'image Git commit'):
                input_commit(context)

    def test_null_scope_is_reset_after_exception(self):
        _, context = self.common_case(nullable=True)
        common = context['ml_input_binding']['common_request']
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': NEW}):
            with self.assertRaisesRegex(RuntimeError, 'forced'):
                with saved_input_scope(context, NEW):
                    self.assertEqual(input_commit(common), context['code_version'])
                    raise RuntimeError('forced')
            self.assertEqual(input_commit(common), NEW)


class NullableCommonSavedCheckTests(SavedEvaluationTests):
    """The whole saved-run suite also covers the real nested-null request shape."""

    def setUp(self):
        common, context = BoundHistoricalInputTests.common_case(self, nullable=True)
        from ml.retraining.recommendation_inputs import FrozenRecommendationInputs
        from ml.retraining.model_inputs import model_run_inputs
        from ml.retraining.steps import utc
        data = fixtures.FrozenInputTests('runTest')
        data.setUp()
        self.addCleanup(data.doCleanups)
        # Reuse the existing rankable fixture and production policy. Only align
        # its synthetic timestamps to the common fixture's three frozen periods.
        split = utc(common.rec['validation_start_utc']).timestamp()
        cutoff = utc(context['cutoff_utc']).timestamp()

        def shifted(value, user):
            delta = (cutoff - data.fixture.cutoff if 53 <= int(user) <= 56
                     else split - data.fixture.split)
            return datetime.fromtimestamp(utc(value).timestamp() + delta, timezone.utc).isoformat()

        for row in data.events:
            row['event_time_utc'] = shifted(row['event_time_utc'], row['user_id'])
        for row in data.requests:
            for key in ('read_at_utc', 'truth_final_at_utc', 'last_raw_session_event_utc'):
                row[key] = shifted(row[key], row['user_id'])
        data.save_rows('events.jsonl', data.events)
        data.save_rows('requests.jsonl', data.requests)
        sample = json.loads((data.root/'sample.json').read_bytes())
        write_json(data.root/'sample.json', {**sample, 'version': context['sample_version']})
        for key, name in (('events', 'events.jsonl'), ('requests', 'requests.jsonl'),
                          ('sample_manifest', 'sample.json')):
            path = data.root/name
            common.rec[key] = {'path': str(path), 'sha256': saved.checksum(path)}
        common.rec['selection'].update(sample_user_list_sha256=data.spec['selection']['sample_user_list_sha256'],
            last_training_event_utc=data.requests[39]['last_raw_session_event_utc'])
        common.rec['current_bundle'] = {**data.spec['current_bundle'],
            'version': context['current_version'],
            'ready_at_utc': datetime.fromtimestamp(cutoff - 1, timezone.utc).isoformat()}
        common.rec['candidate_relation_ready_at_utc'] = datetime.fromtimestamp(cutoff + 1, timezone.utc).isoformat()
        write_json(common.rec_path, common.rec)
        os.environ['ML_RECOMMENDATION_INPUT_SHA256'] = saved.checksum(common.rec_path)
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': context['code_version']}):
            context = model_run_inputs(context['ml_input_binding']['common_request'], common.audit, common.targets)
        inputs = FrozenRecommendationInputs(common.rec_path, saved.checksum(common.rec_path), common.root/'common-runs')

        def train():
            with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': context['code_version']}):
                selected = inputs.training_input(context)
                directory = inputs.output_root/context['run_id']/'rec_model'
                export = inputs.build_relations(context, selected, directory/'relations')
                version = json.loads((export/'manifest.json').read_bytes())['retriever_version']
                stage = saved.RecommendationStages(directory, inputs, repeats=20)
                return stage, stage.train(context, selected, version), export

        self.case = SimpleNamespace(root=common.root, context=context, inputs=inputs, spec=common.rec, train=train)
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': context['code_version']}):
            self.prepare_plan()


if __name__ == '__main__':
    unittest.main()
