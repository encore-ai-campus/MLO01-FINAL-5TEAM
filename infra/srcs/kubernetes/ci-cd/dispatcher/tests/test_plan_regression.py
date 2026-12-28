"""Freeze the pre-refactor path -> CI -> receipt -> Argo CD contract offline."""
import hashlib
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

DISPATCH = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(DISPATCH), str(DISPATCH.parent / 'argocd')]
import ci
import release

K8S = 'infra/srcs/kubernetes/'
FEEDBACK = 'feedback-bronze-1216'
REGISTRY = 'seonghyeonjo2/final-project'

# Independent expectations: never derive these from services.yaml or release.ORDER.
IMAGES = {
    'frontend': ('web', ['frontend', 'cart-worker']),
    'backend': ('api', ['backend']),
    'conversion-worker': ('conversion-worker', ['conversion-request-worker']),
    'ml': ('ml-train', ['airflow-worker-release']),
    'redis-consumer': ('data06', ['redis-consumer', 'replay']),
    'spark': ('spark-stream', ['spark', 'delta']),
    'spark-decision': ('spark-decision', ['spark-nov-full']),
    'day-close': ('daily-batch', ['day-close']),
    'airflow': ('airflow-control', ['airflow']),
    'airflow-task': ('airflow-task', ['airflow-task-release']),
    'mlflow': ('mlflow', ['mlflow']),
}
ORDER = ['mlflow', 'airflow-task-release', 'airflow', 'backend',
         'conversion-request-worker', 'frontend', 'cart-worker', 'day-close',
         'replay', 'redis-consumer', 'spark', 'spark-nov-full', 'delta', FEEDBACK]
STREAMS = {'redis-consumer', 'spark', 'spark-nov-full', 'delta', FEEDBACK}


class PlanRegression(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.git('init', '-q', '--object-format=sha1')
        self.head = self.commit('README.md')

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-c', 'user.name=CI', '-c', 'user.email=ci@example.invalid',
             '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=disabled-hooks',
             '-c', 'core.autocrlf=false', *args], cwd=self.repo, text=True).strip()

    def commit(self, *paths):
        for name in paths:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            with path.open('a', encoding='utf-8') as stream:
                stream.write('fixture\n')
        self.git('add', '--', *paths)
        self.git('commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def prepare(self, *paths, full=False):
        base = self.head
        self.head = self.commit(*paths)
        return ci.prepare(self.repo, base, self.head, full=full)

    def assert_flow(self, plan, jobs, *, feedback=False, manifests=(), manual=(),
                    streams=False, profile='spark'):
        self.assertFalse(plan['review_required'])
        self.assertEqual(plan['ci']['builds'], {j: IMAGES[j][0] for j in jobs})
        self.assertEqual(plan['ci']['validate_manifests'], sorted(manifests))
        receipts = {}
        tags = {}
        expected = {}
        apps = {m: {} for m in manifests if m not in manual}
        for job in jobs:
            role, targets = IMAGES[job]
            if feedback and job == 'spark':
                targets = [*targets, FEEDBACK]
            sha = self.head if job == 'ml' else self.head[:7]
            tags[job] = f'{REGISTRY}:{role}-sha-{sha}'
            receipts[job] = 'sha256:' + hashlib.sha256(job.encode()).hexdigest()
            pinned = f'{tags[job]}@{receipts[job]}'
            expected[role] = {'image': pinned, 'targets': targets}
            for target in targets:
                app = 'airflow' if target == 'airflow-worker-release' else target
                apps.setdefault(app, {})[target] = pinned

        self.assertEqual(plan['tags'], tags)
        candidate = ci.candidate(plan, receipts, True)
        self.assertEqual(candidate['images'], expected)
        self.assertEqual(candidate['manifests'], sorted(manifests))
        result = release.build_plan(candidate, feedback=feedback, streams=streams, profile=profile)
        self.assertEqual(result['commit'], self.head)
        self.assertEqual(result['manual_manifests'], sorted(manual))
        actual = result['applications']
        self.assertEqual(list(actual), [app for app in ORDER if app in apps])
        self.assertEqual({name: item['images'] for name, item in actual.items()}, apps)
        for name, item in actual.items():
            action = 'sync'
            if name in STREAMS:
                action = 'guarded' if streams and apps[name] else 'hold-stream'
            if name in ('spark', 'spark-nov-full') and name != profile:
                action = 'inactive-profile'
            if name == 'airflow-task-release' and not apps[name]:
                action = 'needs-task-image'
            self.assertEqual(item['action'], action, name)
            self.assertEqual(item['template_only'], name in ('day-close', 'replay', 'airflow-task-release'))

    def test_committed_paths_through_release(self):
        # Each commit is compared to its predecessor, so unrelated earlier files
        # must not cause additional builds in later subtests.
        cases = [
            ('web/store/views.py', ['frontend']),
            ('web/recommendation_api/main.py', ['backend']),
            ('web/recommendation_api/conversion_request_worker.py', ['conversion-worker']),
            ('ml/rec_model/ranking_training.py', ['ml']),
            ('ml/rec_model/inference.py', ['backend', 'ml']),
            ('ml/retraining/steps.py', ['airflow', 'airflow-task', 'ml']),
            ('data-pipeline/data09/exploration_collector.py', ['redis-consumer']),
            ('data-pipeline/data06/redis_consumer.py', ['day-close', 'redis-consumer', 'spark']),
            (K8S + 'delta/Dockerfile', ['day-close', 'spark']),
            (K8S + 'day-close/run.py', []),
            ('data-pipeline/data09/run.py', ['day-close']),
            ('data-pipeline/data06/online_features/daily_interest.py', ['backend', 'day-close', 'redis-consumer', 'spark']),
            (K8S + 'airflow/Dockerfile.task', ['airflow-task']),
            (K8S + 'airflow/Dockerfile.control', ['airflow']),
            (K8S + 'overlays/spark-nov-full/decision.patch', ['spark-decision']),
            ('mlops/deploy/mlflow/Dockerfile', ['mlflow']),
            ('docs/guide.md', []),
            (K8S + 'ci-cd/dispatcher/tests/test_ci.py', []),
        ]
        for path, jobs in cases:
            with self.subTest(path=path):
                plan = self.prepare(path)
                self.assert_flow(plan, jobs)
                if path.endswith('ranking_training.py'):
                    self.assertEqual(plan['ci']['checks'], ['backend', 'ml'])
                if path.endswith('test_ci.py'):
                    self.assertEqual(plan['ci']['checks'], ['dispatcher'])

    def test_manifests_only_keep_operator_manual(self):
        plan = self.prepare(K8S + 'frontend/deployment.yaml', K8S + 'airflow/task/pod-template.yaml',
                            K8S + 'spark-operator/values.yaml', K8S + 'spark-operator/streaming/decision.yaml',
                            K8S + 'spark-operator/streaming/delta.yaml')
        manual = ['spark-operator', 'spark-decision', 'spark-delta']
        self.assert_flow(plan, [], manifests=['frontend', 'airflow-task-release', *manual], manual=manual)

    def test_full_release_and_feedback_activation(self):
        plan = self.prepare('docs/guide.md', full=True)
        self.assert_flow(plan, IMAGES)
        feedback_path = K8S + 'feedback/deployment.yaml'
        plan = self.prepare(feedback_path, 'data-pipeline/data06/stream.py')
        self.assert_flow(plan, ['day-close', 'redis-consumer', 'spark'],
                         feedback=True, manifests=[FEEDBACK])
        plan = self.prepare('docs/guide.md', full=True)
        self.assert_flow(plan, IMAGES, feedback=True, streams=True, profile='spark-nov-full')

    def test_unmapped_input_blocks_candidate_even_with_receipts(self):
        plan = self.prepare('web/store/views.py', 'unknown/new_feature.py')
        self.assertTrue(plan['review_required'])
        self.assertEqual(plan['cd_candidates'], {'images': {}, 'manifests': []})
        with self.assertRaises(ValueError):
            ci.candidate(plan, dict.fromkeys(plan['tags'], 'sha256:' + 'a' * 64), True)


if __name__ == '__main__':
    unittest.main()
