"""Offline only. Never use real credentials or send requests."""
import base64
import subprocess
import unittest
from unittest.mock import patch

from infra.srcs.kubernetes.replay import start
from infra.srcs.support.rustfs import airflow_replay as ar


class AirflowAccess(unittest.TestCase):
    def setUp(self):
        self.end = start.retraining_end('10')
        self.training = dict(ar.schedule('sample'), AWS_DEFAULT_REGION='us-east-1',
                             MODEL_BUCKET=ar.BUCKET, AWS_ENDPOINT_URL_S3=ar.ENDPOINT)
        self.secret = {k: base64.b64encode(b'fixture-only') for k in ('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY')}

    def test_windows(self):
        for speed, n, last in [('10', 28, '2019120318'), ('15', 34, '2019120506')]:
            daily, models = ar.policy('sample', start.retraining_end(speed))['Statement']
            self.assertEqual(daily['Resource'], [ar.ARN + 'day-close/sample/*'])
            self.assertEqual(daily['Action'], ['s3:GetObject'])
            self.assertEqual(models['Action'], ['s3:GetObject', 's3:PutObject'])
            self.assertEqual(len(set(models['Resource'])), n * 2)
            self.assertEqual(models['Resource'][0], ar.ARN + 'trials/sample-2019112700/rec_model/*')
            self.assertEqual(models['Resource'][-1], ar.ARN + f'trials/sample-{last}/conversion_model/*')
        for run in ['*', 'other/x', 'bad?', 'a\n']:
            with self.assertRaises(ValueError):
                ar.policy(run, self.end)

    @patch('subprocess.run')
    def test_probes(self, curl):
        def reply(cmd, **kwargs):
            self.assertNotIn('fixture-only', str(cmd))
            self.assertIn(b'fixture-only', kwargs['input'])
            if 'PUT' in cmd:
                self.assertIn('?partNumber=1&uploadId=', cmd[-1])
                self.assertIn('/trials/sample-', cmd[-1])
                code = 'NoSuchUpload'
            else:
                self.assertIn('GET', cmd)
                code = 'NoSuchKey'
            return subprocess.CompletedProcess(cmd, 0, f'<Error><Code>{code}</Code></Error>\n404'.encode())
        curl.side_effect = reply
        with patch.object(start, 'read_object', side_effect=[
                {'data': self.training}, {'data': self.secret}, {'data': self.secret}]) as read:
            start.verify_airflow_access(start.KUBE, 'sample', '10')
        self.assertEqual([c.args[-1] for c in read.call_args_list],
                         ['airflow-training', 'airflow-model-access', 'mlflow-env'])
        self.assertEqual(curl.call_count, 225)

    def test_registration_denied(self):
        with patch.object(start, 'read_object', side_effect=[
                {'data': self.training}, {'data': self.secret}, {'data': self.secret}]), \
                patch.object(ar, '_probe', side_effect=[None] * 113 + [RuntimeError('denied')]):
            with self.assertRaisesRegex(RuntimeError, 'mlflow-env: denied'):
                start.verify_airflow_access(start.KUBE, 'sample', '10')

    @patch('subprocess.run')
    def test_no_ambiguous_success(self, curl):
        for raw in [b'403', b'<Error><Code>AccessDenied</Code></Error>\n403',
                    b'<Error><Code>NoSuchBucket</Code></Error>\n404', b'<Ok/>\n200']:
            curl.return_value = subprocess.CompletedProcess([], 0, raw)
            with self.assertRaises(RuntimeError):
                ar.verify('sample', self.end, self.training, self.secret)
        curl.side_effect = subprocess.TimeoutExpired('curl', 7)
        with self.assertRaises(RuntimeError):
            ar.verify('sample', self.end, self.training, self.secret)

    @patch('subprocess.run')
    def test_bad_config(self, curl):
        for key in self.training:
            with self.assertRaises(ValueError):
                ar.verify('sample', self.end, {**self.training, key: 'wrong'}, self.secret)
        with self.assertRaises(ValueError):
            ar.verify('sample', self.end, self.training, {})
        curl.assert_not_called()
