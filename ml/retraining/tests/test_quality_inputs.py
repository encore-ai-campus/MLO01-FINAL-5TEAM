"""Contract-only quality dispatch tests; no fitting, publication or real S3 calls."""
from copy import deepcopy
from io import BytesIO
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from ml.retraining.parquet_quality import FORMAT, gate_audit
from ml.retraining.quality_inputs import load_quality_audit
from ml.retraining.tests import test_parquet_quality as fixtures


class SharedQualityInputTests(unittest.TestCase):
    def setUp(self):
        case = fixtures.ParquetQualityTests()
        case.setUp()
        self.addCleanup(case.doCleanups)
        self.case = case
        self.request = {key: deepcopy(value) for key, value in case.request.items()
                        if key not in ("model", "current_version", "code_version")}
        self.request["models"] = {name: {"current_version": name + "-current", "code_version": "a"*40,
                                         "evaluation_period_utc": self.request["evaluation_period_utc"]}
                                  for name in ("conversion_model", "rec_model")}
        self.s3 = Mock()

    def test_common_official_request_uses_real_receipt_without_delta_or_S3(self):
        for versions in (None, {}):
            request = {**self.request, "delta_versions": versions}
            before = deepcopy(request)
            result = load_quality_audit(self.s3, "unused-for-official-files", request)
            self.assertEqual(result, gate_audit(request))
            self.assertEqual(request, before)
            self.assertNotIn("delta_versions", result)
        self.s3.assert_not_called()
        self.assertEqual(self.s3.mock_calls, [])

    def test_actual_delta_loader_and_zero_version_are_preserved(self):
        request = {"run_id": "replay-run", "snapshot_id": "replay-snapshot", "audit_attempt": 1,
                   "delta_versions": {"silver_behavior": 0}}
        row = {"run_id": request["run_id"], "snapshot_id": request["snapshot_id"], "attempt": 1,
               "delta_versions": request["delta_versions"], "status": "pass"}
        self.s3.get_object.return_value = {"Body": BytesIO(json.dumps(row).encode()), "ETag": "fixture"}
        self.assertEqual(load_quality_audit(self.s3, "existing-bucket", request), row)
        self.s3.get_object.assert_called_once_with(Bucket="existing-bucket", Key="quality/replay-run/replay-snapshot/1.json")

    def test_equal_model_periods_work_without_a_common_top_level_period(self):
        request = deepcopy(self.request)
        request.pop('evaluation_period_utc')
        before = deepcopy(request)
        self.assertEqual(load_quality_audit(self.s3,'unused',request),gate_audit(self.request))
        self.assertEqual(request,before)
        self.assertEqual(self.s3.mock_calls, [])

    def test_different_or_missing_model_periods_do_not_silently_choose_one(self):
        for change in ('different','missing'):
            request = deepcopy(self.request)
            request.pop('evaluation_period_utc')
            if change == 'different':
                request['models']['rec_model']['evaluation_period_utc'] = ['2019-11-02T00:00:00Z','2019-11-04T00:00:00Z']
            else:
                request['models']['rec_model'].pop('evaluation_period_utc')
            with self.subTest(change=change), self.assertRaises(ValueError):
                load_quality_audit(self.s3,'unused',request)
        self.assertEqual(self.s3.mock_calls, [])

    def test_delta_version_mismatch_is_not_reinterpreted_as_an_official_file(self):
        request = {"run_id": "replay-run", "snapshot_id": "replay-snapshot", "audit_attempt": 1,
                   "delta_versions": {"silver_behavior": 0}}
        row = {"run_id": request["run_id"], "snapshot_id": request["snapshot_id"], "attempt": 1,
               "delta_versions": {"silver_behavior": 1}}
        self.s3.get_object.return_value = {"Body": BytesIO(json.dumps(row).encode()), "ETag": "fixture"}
        with self.assertRaises(ValueError):
            load_quality_audit(self.s3, "existing-bucket", request)

    def test_missing_delta_versions_still_fail_in_the_existing_replay_contract(self):
        request = {"run_id": "replay-run", "snapshot_id": "replay-snapshot", "audit_attempt": 1,
                   "delta_versions": {}}
        self.s3.get_object.return_value = {"Body": BytesIO(b'{"delta_versions": {}}'), "ETag": "fixture"}
        with self.assertRaises(ValueError):
            load_quality_audit(self.s3, "existing-bucket", request)

    def test_official_failure_SQL_error_and_missing_check_never_fall_back_to_S3(self):
        for outcome in ("execution_error", "missing_check", "violation"):
            self.case.change_report(0, lambda report: report["check_rows"][0].update(result=outcome))
            request = {**self.request, "quality_receipt": self.case.request["quality_receipt"]}
            with self.subTest(outcome=outcome), self.assertRaises(ValueError):
                load_quality_audit(self.s3, "unused", request)
        self.assertEqual(self.s3.mock_calls, [])

    def test_unknown_mode_fake_delta_or_receipt_hash_are_rejected(self):
        changes = ({"mode": "normal"}, {"input_format": "unknown"},
                   {"delta_versions": {"silver_behavior": 0}},
                   {"quality_receipt": {**self.request["quality_receipt"], "sha256": "0"*64}})
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                load_quality_audit(self.s3, "unused", {**self.request, **change})
        self.assertEqual(self.s3.mock_calls, [])

    def test_source_and_checker_content_must_match_the_pinned_receipt(self):
        original = deepcopy(self.request)
        self.case.receipt["checker"]["data09/quality_gate.py"] = "f"*64
        self.case.save()
        with self.assertRaises(ValueError):
            load_quality_audit(self.s3, "unused", {**original, "quality_receipt": self.case.request["quality_receipt"]})
        self.assertEqual(self.s3.mock_calls, [])

    def shared_quality_task(self, request):
        package = importlib.util.find_spec('mlops')
        source = next(Path(root)/'retraining_dag.py' for root in package.submodule_search_locations
                      if (Path(root)/'retraining_dag.py').is_file())
        functions = {}
        def task(fn):
            functions[fn.__name__] = fn
            return lambda *args, **kwargs: SimpleNamespace(task_id=fn.__name__)
        class DAG:
            def __init__(self,*args,**kwargs):self.max_active_runs=kwargs['max_active_runs']
            def __enter__(self):return self
            def __exit__(self,*args):return False
        sdk = SimpleNamespace(DAG=DAG,task=task,
            get_current_context=lambda: {'dag_run':SimpleNamespace(run_id=request['run_id'],conf=request)})
        boto = SimpleNamespace(client=Mock(return_value=self.s3))
        module_spec = importlib.util.spec_from_file_location('quality_dag_contract',source)
        module = importlib.util.module_from_spec(module_spec)
        # Load and build the real factory; do not replace its quality callback.
        with patch.dict(sys.modules,{'airflow.sdk':sdk,'boto3':boto}), \
             patch.dict(__import__('os').environ,{'MODEL_BUCKET':'existing-bucket'}):
            module_spec.loader.exec_module(module)
            with patch.object(module,'add_model_tasks') as paths, \
                 patch('ml.retraining.quality_inputs.load_quality_audit',wraps=load_quality_audit) as dispatch:
                dag = module.shared_dag(object(),targets={})
                self.assertEqual(dag.max_active_runs,1)
                self.assertEqual([call.args[0] for call in paths.call_args_list],['conversion_model','rec_model'])
                self.assertIs(functions['request'](),request)
                result = functions['quality'](request)
                dispatch.assert_called_once_with(self.s3,'existing-bucket',request)
        boto.client.assert_called_once_with('s3')
        return result

    def test_real_shared_DAG_quality_dispatches_official_input_without_injected_loader(self):
        before = deepcopy(self.request)
        result = self.shared_quality_task(self.request)
        self.assertEqual(result,gate_audit(self.request))
        self.assertEqual(self.request,before)
        self.assertEqual(self.s3.mock_calls, [])

    def test_real_shared_DAG_quality_keeps_the_existing_Delta_audit_path(self):
        request = {'run_id':'replay-run','snapshot_id':'replay-snapshot','audit_attempt':1,
                   'delta_versions':{'silver_behavior':0}}
        row = {'run_id':request['run_id'],'snapshot_id':request['snapshot_id'],'attempt':1,
               'delta_versions':request['delta_versions'],'status':'pass'}
        self.s3.get_object.return_value = {'Body':BytesIO(json.dumps(row).encode()),'ETag':'fixture'}
        self.assertEqual(self.shared_quality_task(request),row)
        self.s3.get_object.assert_called_once_with(Bucket='existing-bucket',Key='quality/replay-run/replay-snapshot/1.json')


if __name__ == "__main__":
    unittest.main()
