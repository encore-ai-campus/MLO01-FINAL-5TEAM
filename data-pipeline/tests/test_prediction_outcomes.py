from datetime import datetime, timedelta, timezone
import unittest
import subprocess
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'data06'))
from prediction_outcomes import label_group
START = datetime(2019,10,31,23,55,tzinfo=timezone.utc)

class LabelPartitionTests(unittest.TestCase):
    def visit(self):
        return {'replay_run_id':'run-a','session_id':'visit','user_id':'7','started_at_utc':START,
            'last_event_at_utc':START+timedelta(seconds=1),'complete_before_utc':START+timedelta(days=1),
            'label_status':'confirmed','has_late':False}

    def prediction(self,**extra):
        return {'replay_run_id':'run-a','prediction_id':'pred','request_id':None,'log_id':'pred','session_id':'visit',
                'user_id':'7','source':'replay','predicted_at':START,**extra}

    def label(self,visit,**extra):
        records=[('session',visit),('prediction',self.prediction(**extra))]
        return list(label_group((('run-a','visit'),records),'snapshot',True,START+timedelta(days=1)))[0]

    def test_negative_requires_completion_strictly_after_close(self):
        visit=self.visit()
        close=visit['last_event_at_utc']+timedelta(minutes=30,seconds=1)
        for delta in (-1,0,1):
            row=self.label({**visit,'complete_before_utc':close+timedelta(seconds=delta)})
            self.assertEqual(row[10:13],(0,'final',None) if delta>0 else
                             (None,'pending','completion_boundary_not_past_close'))

    def test_late_and_open_are_not_negative(self):
        self.assertEqual(self.label({**self.visit(),'has_late':True})[10:13],
                         (None,'excluded','late_event_in_visit'))
        self.assertEqual(self.label({**self.visit(),'label_status':'open_at_end'})[10:13],
                         (None,'pending','visit_open'))

    def test_demo_load_and_user_mismatch_are_excluded(self):
        for source in ('web','loadtest','human_demo','load_test'):
            self.assertEqual(self.label(self.visit(),source=source)[10:13],(None,'excluded',source))
        self.assertEqual(self.label(self.visit(),user_id='8')[10:13],(None,'excluded','user_mismatch'))

    def test_future_purchase_snapshot_is_rejected(self):
        record={'event_id':'future','purchase_at_utc':START+timedelta(days=1)}
        with self.assertRaisesRegex(ValueError,'FUTURE_PURCHASE'):
            list(label_group((('run-a','visit'),[('purchase',record),('prediction',self.prediction())]),
                             'snapshot',True,START+timedelta(days=1)))


class OptionalRuntimeImportTests(unittest.TestCase):
    def test_classifier_tests_run_without_spark_or_delta(self):
        code = '''
import importlib.abc
import sys
import unittest
class NoSparkOrDelta(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('pyspark', 'delta'):
            raise ModuleNotFoundError(fullname)
sys.meta_path.insert(0, NoSparkOrDelta())
suite = unittest.defaultTestLoader.loadTestsFromName('tests.test_prediction_outcomes.LabelPartitionTests')
result = unittest.TextTestRunner(verbosity=2).run(suite)
assert result.testsRun == 4 and result.wasSuccessful()
assert not any(k.split('.')[0] in ('pyspark', 'delta') for k in sys.modules)
'''
        # The child must not depend on an inherited worker-only data06 PYTHONPATH.
        pipeline = Path(__file__).resolve().parents[1]
        code = 'import sys\nsys.path.insert(0, ' + repr(str(pipeline / 'data06')) + ')\n' + code
        result = subprocess.run([sys.executable, '-c', code], cwd=pipeline,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
