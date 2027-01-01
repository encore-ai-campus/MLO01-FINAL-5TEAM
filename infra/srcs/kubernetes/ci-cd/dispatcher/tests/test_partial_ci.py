"""Offline coverage of CI profiles, isolated TTL discovery and partial CD receipts."""
import ast
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import checks
import ci
import data_checks
import success


class Profiles(unittest.TestCase):
    def test_redis_short_inventory_includes_future_short_methods(self):
        source = HERE.parents[4] / 'data-pipeline/tests/test_session_safety_ttl.py'
        cls, = [x for x in ast.parse(source.read_bytes()).body
                if isinstance(x, ast.ClassDef) and x.name == 'ActualSafetyTTLTests']
        methods = {x.name: lambda self: None for x in cls.body if x.name.startswith('test_')}
        methods['__module__'] = 'test_session_safety_ttl'
        methods['test_future'] = lambda self: None
        fixture = type(cls.name, (unittest.TestCase,), methods)
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(fixture)
        with patch.object(unittest.defaultTestLoader, 'loadTestsFromName', return_value=suite):
            short = {case.id() for case in data_checks.select_tests(data_checks.TTL_CLASS)}
        self.assertEqual(short, {case.id() for case in suite} - {data_checks.LONG_TTL})
        self.assertEqual(len(short), 4)
        self.assertIn(data_checks.TTL_CLASS + '.test_ttl_safety_frees_keys_when_cleanup_stops', short)

    def test_manual_ttl_only(self):
        fake = unittest.TestSuite([unittest.FunctionTestCase(lambda: None)])
        with patch.object(sys, 'path', sys.path.copy()), patch.object(sys, 'argv', ['runner', 'redis-ttl']), \
                patch.object(data_checks, 'prepare_redis') as redis, \
                patch.object(data_checks, 'select_tests', return_value=fake) as select, \
                patch.object(data_checks, '_run_redis_worker_tests') as workers:
            data_checks.main()
        select.assert_called_once_with(data_checks.LONG_TTL)
        redis.assert_called_once_with(long_ttl=True)
        workers.assert_not_called()
        ttl = (HERE / 'redis-ttl/Jenkinsfile').read_text(encoding='utf8')
        for denied in ('pollSCM', 'cron(', 'triggers', 'dockerhub-push', 'publish.sh', 'team5-cd'):
            self.assertNotIn(denied, ttl)
        self.assertIn('Cause$UserIdCause', ttl)
        self.assertIn('redis-tests.sh" "$id" redis-ttl', ttl)

    def test_frontend_does_not_run_dispatcher_regression(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(checks, 'python') as py, \
                patch.object(checks, 'Path', return_value=Path(tmp) / 'failed'):
            checks.run_suites({'frontend'}, gitops=True, core=True)
            py.assert_not_called()
            checks.run_suites({'dispatcher'}, gitops=True, core=True)
            self.assertEqual(py.call_count, 3)

    def test_automatic_service_failure_is_local(self):
        with patch.object(checks, 'python', side_effect=checks.subprocess.CalledProcessError(1, 'test')):
            self.assertEqual(checks.core_services({'redis-consumer', 'frontend'}), ['redis-consumer'])

    def test_web_api_use_full_suites_and_only_ml_uses_core(self):
        job = (HERE / 'Jenkinsfile').read_text(encoding='utf8')
        stage = job.split("stage('서비스별 소스 테스트')", 1)[1].split("stage('", 1)[0]
        self.assertIn("target == 'ml' && !manualTests", stage)
        self.assertIn('sh "sh $ci/$target/run-tests.sh"', stage)
        self.assertEqual(stage.count('--core'), 1)
        self.assertIn('sh $ci/ml/run-tests.sh --core', stage)
        for service in ('frontend', 'backend'):
            script = (HERE.parent / service / 'run-tests.sh').read_text(encoding='utf8')
            self.assertNotIn('--core', script)

    def test_full_manual_guard(self):
        job = (HERE / 'Jenkinsfile').read_text(encoding='utf8')
        self.assertIn("booleanParam(name: 'FULL_TEST_ONLY', defaultValue: false", job)
        self.assertIn('publish = trusted && !manualTests', job)
        self.assertIn('when { expression { trusted && !manualTests } }', job)
        self.assertIn('catchInterruptions: false', job)
        self.assertLess(job.index("build job: 'team5-cd'"), job.index('error(lastStep)'))


class PartialRelease(unittest.TestCase):
    def setUp(self):
        head = '1' * 40
        roles = dict(frontend='web', backend='api', ml='ml-train')
        targets = dict(web=['frontend', 'cart-worker'], api=['backend'])
        targets['ml-train'] = ['airflow-worker-release']
        self.plan = dict(head=head, base='2' * 40, review_required=False,
                         gitops_revision='3' * 40, gitops_manual_review=[],
                         ci=dict(checks=list(roles), builds=roles),
                         cd_candidates=dict(images=targets, manifests=[]))
        ci.assign_images(self.plan, head, ci.BuildRequest())
        self.digest = 'sha256:' + 'a' * 64

    def test_failed_model_requires_exact_recheck(self):
        for blocked, survivor in [('ml', 'backend'), ('backend', 'ml')]:
            with self.assertRaisesRegex(ValueError, 'recheck'):
                ci.publication_plan(self.plan, {blocked}, blocked)
            plan = ci.publication_plan(self.plan, {blocked}, survivor)
            receipts = dict.fromkeys(plan['tags'], self.digest)
            release = ci.candidate(plan, receipts, True)
            self.assertNotIn(blocked, release['checks'])
            self.assertEqual(set(release['images']), {'web', self.plan['ci']['builds'][survivor]})
            with self.assertRaises(ValueError):
                ci.candidate(plan, {**receipts, blocked: self.digest}, True)
            with self.assertRaises(ValueError):
                ci.candidate(plan, {survivor: self.digest}, True)

    def test_collect_excludes_failed_reuse_and_exactly_preserves_web_targets(self):
        self.plan['reused'] = {'backend': self.plan['tags']['backend'] + '@' + self.digest}
        with tempfile.TemporaryDirectory() as tmp, patch.object(ci, 'OUT', Path(tmp)), \
                patch.object(sys, 'argv', ['ci.py', 'collect', '--head', self.plan['head'],
                                           '--publish', '--blocked', 'backend', 'ml']):
            (ci.OUT / 'plan.json').write_text(json.dumps(self.plan))
            (ci.OUT / 'frontend.digest').write_text(self.digest)
            ci.main()
            result = json.loads((ci.OUT / 'candidate.json').read_bytes())
            self.assertEqual(set(success.published(result)), {'frontend', 'cart-worker'})
            self.assertEqual(result['checks'], ['frontend'])

    def test_all_failed_and_unknown_service(self):
        with self.assertRaises(ValueError):
            ci.publication_plan(self.plan, {'redis-consumer'}, None)
        plan = ci.publication_plan(self.plan, set(self.plan['tags']), None)
        self.assertFalse(ci.candidate(plan, {}, True)['images'])
