"""Continue a saved model through real packaging, without refitting or rescoring."""

from copy import deepcopy
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

from ml.retraining import saved_evaluation as saved, saved_registration as registration
from ml.retraining.evaluation_provenance import input_commit
from ml.retraining.recommendation_stages import digest_json, write_json
from ml.retraining.steps import training_commit
from ml.retraining.tests import test_saved_evaluation as fixtures

SOURCE = fixtures.SOURCE


class SavedRegistrationTests(unittest.TestCase):
    fixture_class = fixtures.SavedEvaluationTests

    def setUp(self):
        self.base = self.fixture_class('runTest')
        # The nested setup can reject the code receipt after replacing the ML input settings.
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.case = self.base.case
        self.context = self.case.context
        # Packaging tests isolate the registration branch. The real four-request
        # fixture is defer/keep, not production performance evidence. Existing
        # decision tests keep all production thresholds and cover those outcomes.
        self.enterContext(patch('ml.retraining.saved_registration.recommendation_decision', return_value='candidate'))
        self.enterContext(patch('ml.retraining.recommendation_worker.recommendation_decision', return_value='candidate'))
        root = self.base.origin / 'rec_model'
        write_json(root/'request.json', self.context)
        export = next((root/'relations').rglob('manifest.json')).parent
        manifest = json.loads((export/'manifest.json').read_bytes())
        generation = json.loads((export/'export_report.json').read_bytes())
        from ml.rec_model.relation_provenance import relation_times
        cutoff, last = relation_times(manifest, generation)
        relation = {'retriever_version': manifest['retriever_version'],
                    'relation_rows': generation['support']['relations'],
                    'relation_csv_sha256': manifest['checksums']['item_neighbors.csv'],
                    'data_cutoff_at': cutoff.isoformat(), 'train_cutoff_at': last.isoformat()}
        write_json(root/'relation.json', relation)
        write_json(root/'relation-source.json', {'manifest': manifest, 'generation': generation,
            'checksums': {name: saved.checksum(export/name) for name in ('item_neighbors.csv', 'neighbors.json')}})
        self.plan = saved.make_plan(self.base.origin, self.base.plan['input_manifest'],
            self.base.plan['output_directory'], saved.source_snapshot(SOURCE),
            model_sha256=saved.checksum(root/'candidate/ranker.txt'),
            training_record_sha256=saved.checksum(root/'candidate/training.json'))
        self.plan = saved.bind_code(self.plan, {'path': str(self.base.receipt), 'sha256': saved.checksum(self.base.receipt)})
        self.commit = self.base.evaluation_commit
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.commit}), \
                patch('ml.retraining.resource_usage.snapshot', return_value=self.base.memory), \
                patch('ml.retraining.steps.recommendation_decision', return_value='candidate'):
            saved.execute_saved(self.plan, SOURCE)
        self.plan_path = self.case.root/'evaluated-plan.json'
        write_json(self.plan_path, self.plan)
        destination = Path(self.plan['output_directory'])
        ref = lambda path: {'path': str(path), 'sha256': saved.checksum(path)}
        self.spec = {'format': registration.FORMAT, 'evaluation_spec': ref(self.plan_path),
            'evaluation_execution': ref(destination/'evaluation-execution.json'),
            'comparison': ref(destination/'comparison.json'),
            'registration_code_receipt': ref(self.base.receipt)}
        self.origin = self.base.origin
        self.root = root

    def scope(self, spec=None):
        return registration.verified_worker(spec or self.spec, SOURCE, self.case.inputs, self.origin.parent)

    def test_verified_saved_evaluation_packages_model_without_refit_or_rescore(self):
        before = {name: (self.origin/name).read_bytes() for name in self.plan['origin_files']}
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.commit}), \
                patch('ml.retraining.recommendation_stages.RecommendationStages.compare', side_effect=AssertionError('rescore forbidden')), \
                patch('ml.rec_model.ranking_training.fit_ranker', side_effect=AssertionError('refit forbidden')):
            with self.scope() as (worker, context, candidate):
                bundle, receipt, relation = worker.registration_inputs(context, candidate)
                self.assertEqual(worker.registration_inputs(context, candidate), (bundle, receipt, relation))
                self.assertEqual(receipt['code_version'], self.context['code_version'])
                proof = receipt['evaluation_provenance']
                self.assertEqual(proof['training_code_version'], self.context['code_version'])
                self.assertEqual(proof['evaluation_code_version'], self.commit)
                self.assertEqual(proof['registration_code_version'], self.commit)
                self.assertEqual((bundle/'ranker.txt').read_bytes(), (self.root/'candidate/ranker.txt').read_bytes())
                from ml.retraining.ranking_selection import validate_selection_artifacts
                parts = {name: (bundle/name).read_bytes() for name in
                         ('ranker.txt', 'policy.json', 'serving-selection.json', 'ranking-comparison.json')}
                self.assertEqual(validate_selection_artifacts(parts, relation['retriever_version'])['rec_model_version'], candidate)
                self.assertEqual(json.loads((bundle/'price-model.json').read_bytes())['training_input']['saved_evaluation'], proof)
                self.assertEqual(worker.compare(context, candidate)['candidate_version'], candidate)
        self.assertEqual(before, {name: (self.origin/name).read_bytes() for name in before})
        self.assertFalse((self.root/'comparison.json').exists())
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.commit}), self.assertRaisesRegex(ValueError, 'image Git commit'):
            input_commit(self.context)

    def test_registration_check_has_no_output_or_registry_side_effects(self):
        before = {p.relative_to(self.origin).as_posix(): saved.checksum(p) for p in self.origin.rglob('*') if p.is_file()}
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.commit}), \
                patch('ml.retraining.recommendation_stages.RecommendationStages.compare', side_effect=AssertionError('no evaluation')):
            result = registration.check(self.spec, SOURCE, self.case.inputs, self.origin.parent)
        self.assertTrue(result['registration_preflight_passed'])
        self.assertFalse(result['registered'])
        self.assertFalse(result['evaluation_executed'])
        self.assertEqual(before, {p.relative_to(self.origin).as_posix(): saved.checksum(p) for p in self.origin.rglob('*') if p.is_file()})

    def test_corrupt_saved_outputs_model_or_past_code_are_rejected(self):
        destination = Path(self.plan['output_directory'])
        for path in (self.root/'candidate/ranker.txt', destination/'comparison.json',
                     destination/'evaluation/new_bundle.jsonl', self.base.receipt):
            raw = path.read_bytes()
            try:
                path.write_bytes(raw+b' ')
                with self.subTest(path=path.name), self.assertRaises(ValueError):
                    registration.completed_evaluation(self.spec, SOURCE)
            finally:
                path.write_bytes(raw)

    def test_failed_or_ineligible_execution_cannot_continue(self):
        path = Path(self.spec['evaluation_execution']['path'])
        raw = path.read_bytes()
        for change in ({'outcome': 'failed'}, {'decision': 'defer'}, {'model_sha256': '0'*64},
                       {'training_code_version': 'c'*40}, {'registration': True}):
            try:
                write_json(path, {**json.loads(raw), **change})
                spec = deepcopy(self.spec)
                spec['evaluation_execution']['sha256'] = saved.checksum(path)
                with self.subTest(change=change), self.assertRaises(ValueError):
                    registration.completed_evaluation(spec, SOURCE)
            finally:
                path.write_bytes(raw)
        for decision in ('keep', 'defer'):
            with patch('ml.retraining.saved_registration.recommendation_decision', return_value=decision), \
                    self.subTest(decision=decision), self.assertRaisesRegex(ValueError, 'eligible'):
                registration.completed_evaluation(self.spec, SOURCE)

    def test_wrong_request_candidate_root_or_image_remains_rejected(self):
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': self.commit}), self.scope() as (worker, context, candidate):
            for change in ({'run_id': 'other'}, {'code_version': 'c'*40}, {'targets': {}}):
                with self.subTest(change=change), self.assertRaisesRegex(ValueError, 'original request'):
                    worker.compare({**context, **change}, candidate)
            with self.assertRaisesRegex(ValueError, 'candidate'):
                worker.compare(context, 'rec-2026.12.01-999')
            with self.assertRaisesRegex(ValueError, 'image Git commit'):
                training_commit(context)
        with patch.dict(os.environ, {'ML_TRAINING_GIT_COMMIT': 'c'*40}), self.assertRaisesRegex(ValueError, 'image Git commit'):
            with self.scope():
                pass

    def test_configured_worker_dispatches_saved_compare_without_invoking_evaluation(self):
        from ml.retraining.recommendation_worker import ConfiguredWorker
        path = self.case.root/'registration-spec.json'
        write_json(path, self.spec)
        env = {'ML_RECOMMENDATION_REGISTRATION_RESUME_SPEC': str(path),
               'ML_RECOMMENDATION_REGISTRATION_RESUME_SHA256': saved.checksum(path),
               'ML_TRAINING_GIT_COMMIT': self.commit}
        worker = ConfiguredWorker('ml.retraining.recommendation_inputs:create_inputs', self.origin.parent)
        with patch.dict(os.environ, env), patch('ml.retraining.saved_registration.factory', return_value=self.case.inputs), \
                patch('ml.retraining.recommendation_stages.RecommendationStages.compare', side_effect=AssertionError('no evaluation')):
            report = worker.compare(self.context, self.plan['deploy_version'])
            self.assertEqual(report['training_candidate_id'], self.plan['training_candidate_id'])
            with self.assertRaisesRegex(ValueError, 'cannot prepare'):
                worker.train(self.context, {}, 'other')
            with self.assertRaisesRegex(ValueError, 'saved request'):
                worker.compare({**self.context, 'run_id': 'other'}, self.plan['deploy_version'])
            with patch.dict(os.environ, {'ML_RECOMMENDATION_EVALUATION_RESUME_SPEC': str(self.plan_path)}), \
                    self.assertRaisesRegex(ValueError, 'together'):
                worker.compare(self.context, self.plan['deploy_version'])
        with patch.dict(os.environ, {'ML_RECOMMENDATION_REGISTRATION_RESUME_SPEC': str(path),
                                   'ML_RECOMMENDATION_REGISTRATION_RESUME_SHA256': ''}), \
                self.assertRaisesRegex(ValueError, 'both spec'):
            worker.compare(self.context, self.plan['deploy_version'])


class NullableCommonRegistrationTests(SavedRegistrationTests):
    fixture_class = fixtures.NullableCommonSavedCheckTests


if __name__ == '__main__':
    unittest.main()
