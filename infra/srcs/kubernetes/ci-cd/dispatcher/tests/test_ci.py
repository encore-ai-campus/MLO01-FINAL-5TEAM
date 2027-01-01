"""Exercise the dispatcher offline, including a stand-in for the Docker CLI."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import yaml

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import checks
import data_checks
import ci
import detect_changes
import success
from checks import validate_files

SHA = '1234567890' * 4
DIGEST = 'sha256:' + 'b' * 64


class PlanTools(unittest.TestCase):
    def test_ml_and_airflow_test_sources_do_not_build(self):
        rules = detect_changes.load_rules()
        for path in ('ml/rec_model/evaluation/tests/test_example.py',
                     'ml/retraining/tests/test_example.py', 'ml/conversion_model/tests/test_example.py',
                     'mlops/checks/test_replay_automation.py', 'mlops/checks/test_replay_vm.py',
                     'mlops/checks/test_replay_daily.py', 'mlops/test_model_version_auth.py'):
            with self.subTest(path=path):
                plan = detect_changes.plan([path], rules)
                self.assertFalse(plan['review_required'])
                self.assertFalse(plan['ci']['builds'])
                self.assertTrue(set(plan['ci']['checks']) & {'ml', 'airflow', 'airflow-task'})

    def test_pipeline_test_inventory_and_image_isolation(self):
        tests = HERE.parents[4] / 'data-pipeline/tests'
        rules = detect_changes.load_rules()
        plan = detect_changes.plan(['data-pipeline/reco/pipeline.py'], rules)
        self.assertIn('data-pipeline', plan['ci']['checks'])
        self.assertNotIn('spark', plan['ci']['builds'])
        dedicated_redis = {'test_daily_interest_recovery', 'test_interest_publication',
                           'test_online_state_contract', 'test_redis_worker_recovery', 'test_storage_rollback'}
        isolated = data_checks.REDIS + (data_checks.REDIS_WORKER,)
        self.assertTrue(dedicated_redis <= set(isolated))
        self.assertIn('test_session_safety_ttl.ActualSafetyTTLTests', isolated)
        self.assertIn('test_session_lifecycle.SessionLifecycleTests', isolated)
        self.assertIn('test_redis_recovery_ready.ActualRedisReadyTests', isolated)
        selected = data_checks.OFFLINE + data_checks.SPARK
        self.assertEqual(len(selected), len(set(selected)))
        modules = {name.partition('.')[0] for name in selected}
        self.assertFalse(modules & dedicated_redis)
        self.assertFalse(set(selected) & set(isolated))
        modules.update(name.partition('.')[0] for name in isolated)
        self.assertEqual({p.stem for p in tests.glob('test_*.py')}, modules)
        for path in tests.glob('test_*.py'):
            plan = detect_changes.plan(['data-pipeline/tests/' + path.name], rules)
            self.assertIn('spark', plan['ci']['checks'])
            self.assertFalse(plan['ci']['builds'])
        smoke = Path(checks.__file__).with_name('smoke.sh').read_text(encoding='utf-8')
        archive = next(line.strip() for line in smoke.splitlines() if 'tar -cf "$archive"' in line)
        self.assertEqual(archive.split()[3:], ['data-pipeline/tests', 'infra/srcs/kubernetes/ci-cd/dispatcher/data_checks.py'])
        self.assertIn('--pull never --network none --entrypoint sh', smoke)
        self.assertIn('data_checks.py spark', smoke)

    def test_storefront_simple_suites_run_once_before_database(self):
        script = (HERE.parent / 'frontend/run-tests.sh').read_text(encoding='utf8')
        simple, database = script.split('export POSTGRES_PORT=5432')
        core, simple = simple.split('\nelse\n', 1)
        self.assertEqual(core.split().count('store.test_view_ack'), 1)
        for suite in ('cart_payment_label', 'payment_labels', 'shop_renewal', 'view_rotation',
                      'behavior_failure_log', 'view_ack', 'view_delivery', 'receipt_recommendations',
                      'product_photos', 'category_cache.CategoryLoadTests', 'photo_search',
                      'photo_followup', 'photo_dialog_contract'):
            target = 'store.test_' + suite
            self.assertEqual(simple.split().count(target), 1, target)
            self.assertNotIn(target, database.split())

    def test_storefront_separates_optional_vision_and_database_tests(self):
        script = (HERE.parent / 'frontend/run-tests.sh').read_text(encoding='utf8')
        simple, database = script.split('export POSTGRES_PORT=5432')
        category = 'store.test_category_cache.CategoryMenuTests'
        self.assertEqual(database.split().count(category), 1)
        self.assertNotIn(category, simple)
        self.assertNotIn('store.test_pg_failover', script)
        for module, case, names in (
            ('accent', 'AccentSearchTests', ['explicit_roles', 'continuation', 'reject_ambiguous_or_repeated']),
            ('shade', 'ShadeTests', ['refine_by_shade', 'switch_to_black']),
        ):
            prefix = 'store.test_photo_' + module
            actual = [name for name in simple.split() if name.startswith(prefix)]
            self.assertCountEqual(actual, [f'{prefix}.{case}.test_{suffix}' for suffix in names])
            self.assertNotIn(prefix, database)

    def test_coupon_tests_run_once_after_postgres_is_ready(self):
        script = (HERE.parent / 'frontend/run-tests.sh').read_text(encoding='utf8')
        before, database = script.split('export POSTGRES_PORT=5432')
        suite = 'store.test_screen_reflection'
        self.assertEqual(before.count(suite), 0)
        self.assertEqual(database.split().count(suite), 1)
        self.assertLess(database.index('psycopg.connect('), database.index('manage.py test'))
        self.assertLess(database.index('manage.py test'), database.index(suite))

    def test_monitoring_renders_only_changed_configmap_inputs(self):
        prefix = 'infra/srcs/kubernetes/prometheus/'
        paths = [prefix + 'data-alerts/' + name for name in ('local-limits.json', 'dispatch.py')]
        plan = detect_changes.plan(paths, detect_changes.load_rules())
        with patch.object(sys, 'argv', ['checks.py']), patch('checks.validate_files'), \
                patch.object(Path, 'read_text', return_value=json.dumps(plan)), \
                patch('checks.shutil.which', return_value='kubectl'), \
                patch('checks.subprocess.run') as run, patch('checks.run_suites'):
            checks.main()
        renders = [call for call in run.call_args_list if 'kustomize' in call.args[0]]
        self.assertEqual(len(renders), 1)
        self.assertEqual(Path(renders[0].args[0][-1]), Path(prefix + 'data-alerts'))
        self.assertTrue(renders[0].kwargs['check'])

    def test_web_api_disposable_redis_is_pod_local(self):
        for service, agent, suites in (
            ('frontend', 'web-agent.yaml', ('PurchaseRetryRepairTests', 'RestoreAtomicRedisTests',
                                           'ReplayClockRedisIntegrationTests')),
            ('backend', 'api-agent.yaml', ('DetailDatabaseTests',)),
        ):
            with self.subTest(service=service):
                folder = HERE.parent / service
                pod = yaml.safe_load((folder / agent).read_text(encoding='utf8'))['spec']
                self.assertFalse(pod.get('hostNetwork'))
                containers = {c['name']: c for c in pod['containers']}
                cache = containers['redis']
                self.assertRegex(cache['image'], r'^redis@sha256:[0-9a-f]{64}$')
                self.assertEqual(cache['command'], ['redis-server'])
                args = cache['args']
                self.assertEqual(args[args.index('--bind') + 1], '127.0.0.1')
                self.assertEqual(args[args.index('--requirepass') + 1], '$(REDISCLI_AUTH)')
                self.assertEqual(args[args.index('--appendonly') + 1], 'no')
                self.assertEqual(args[args.index('--save') + 1], '')
                self.assertNotIn('ports', cache)
                volumes = {v['name']: v for v in pod['volumes']}
                self.assertEqual(volumes[cache['volumeMounts'][0]['name']]['emptyDir']['medium'], 'Memory')
                for name, key in (('python', 'CI_REDIS_POD_UID'), ('redis', 'REDISCLI_AUTH')):
                    env = next(v for v in containers[name]['env'] if v['name'] == key)
                    self.assertEqual(env['valueFrom']['fieldRef']['fieldPath'], 'metadata.uid')
                script = (folder / 'run-tests.sh').read_text(encoding='utf8')
                port = args[args.index('--port') + 1]
                self.assertIn('redis://:${CI_REDIS_POD_UID}@127.0.0.1:' + port, script)
                self.assertIn('127.0.0.1 -p ' + port, cache['readinessProbe']['exec']['command'][-1])
                for suite in suites:
                    self.assertEqual(script.count(suite), 1)

    def test_disposable_redis_identity_required_before_fixtures(self):
        module = MagicMock()
        client = module.Redis.return_value.__enter__.return_value
        client.info.return_value = {'run_id': 'fresh'}
        with patch.dict(sys.modules, redis=module), patch.dict(os.environ, clear=True):
            with self.assertRaisesRegex(SystemExit, 'identity required'):
                data_checks.prepare_redis()
            module.Redis.assert_not_called()
            os.environ['CI_DISPOSABLE_REDIS_ID'] = 'stale'
            with self.assertRaisesRegex(SystemExit, 'Unexpected Redis'):
                data_checks.prepare_redis()
            self.assertNotIn('DATA09_TEST_REDIS_URL', os.environ)
            self.assertNotIn('DATA01_TEST_SIX_MINUTES', os.environ)
            os.environ.update(CI_DISPOSABLE_REDIS_ID='fresh', DATA01_TEST_OUTPUT='unused',
                              DATA06_REDIS_SENTINELS='unused', DATA06_REDIS_SENTINEL_MASTER='unused',
                              DATA04_TEST_REDIS_URL='redis://unused.invalid')
            data_checks.prepare_redis()
            module.Redis.assert_called_with(host='127.0.0.1', port=6379, socket_connect_timeout=3, socket_timeout=3)
            self.assertFalse(set(os.environ) & {'DATA06_REDIS_SENTINELS', 'DATA06_REDIS_SENTINEL_MASTER',
                                                'DATA01_TEST_OUTPUT'})
            for group in ('DATA01', 'DATA04', 'DATA09'):
                self.assertEqual(os.environ[group + '_TEST_REDIS_URL'], 'redis://127.0.0.1:6379')
            self.assertNotIn('DATA01_TEST_SIX_MINUTES', os.environ)
            data_checks.prepare_redis(long_ttl=True)
            self.assertEqual(os.environ['DATA01_TEST_SIX_MINUTES'], '1')
            data_checks.prepare_redis()
            self.assertNotIn('DATA01_TEST_SIX_MINUTES', os.environ)

    def test_redis_worker_failure_stops_remaining_checks(self):
        cases = MagicMock()
        cases.__iter__.return_value = [unittest.FunctionTestCase(lambda: None)] * 2
        with patch.object(sys, 'argv', ['data_checks.py', 'redis']), patch.object(sys, 'path', sys.path.copy()), \
                patch.object(data_checks, 'prepare_redis'), \
                patch.object(unittest.defaultTestLoader, 'loadTestsFromName', return_value=cases), \
                patch('data_checks.subprocess.run', side_effect=subprocess.CalledProcessError(1, 'fixture')) as run:
            with self.assertRaises(subprocess.CalledProcessError):
                data_checks.main()
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0][-2], 'redis-worker')
            self.assertTrue(run.call_args.kwargs['check'])

    def test_pipeline_offline_selection(self):
        for targets in ({'spark'}, {'spark-decision'}, {'live-spark-decision'}, {'data-pipeline'},
                        {'redis-consumer'}, {'spark', 'day-close', 'redis-consumer', 'ml'}):
            with self.subTest(targets=targets), patch('checks.python') as invoke, \
                    patch('checks.subprocess.run') as run:
                checks.run_suites(targets)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0][-2:], [checks.CI / 'dispatcher/data_checks.py', 'offline'])
                self.assertTrue(run.call_args.kwargs['check'])
                modules = [c.args[-1] for c in invoke.call_args_list]
                self.assertEqual('infra.test.day_close_boundary_test' in modules, 'day-close' in targets)
                self.assertEqual('infra.test.redis_lag_test' in modules, 'redis-consumer' in targets)

    def test_airflow_offline_checks_once_before_builds(self):
        for targets in ({'airflow'}, {'airflow-task'}, {'day-close'}, {'airflow', 'airflow-task'},
                        {'ml'}, {'ml', 'airflow'}, {'frontend'}):
            with self.subTest(targets=targets), patch('checks.python'), \
                    patch('checks.subprocess.run') as run, patch.dict(os.environ, CD_APPLY_ENABLED='true'):
                checks.run_suites(targets)
                if 'ml' in targets or 'frontend' in targets:
                    run.assert_not_called()
                else:
                    self.assertEqual(sum(c.args[0][-1] == '--airflow-only' for c in run.call_args_list), 1)
                    run.assert_called_with(['sh', checks.CI / 'ml/run-tests.sh', '--airflow-only'],
                                           check=True, env=checks.test_environment())
                    self.assertNotIn('CD_APPLY_ENABLED', run.call_args.kwargs['env'])

    def test_live_cd_settings_do_not_select_offline_test_mode(self):
        with patch.dict(os.environ, CD_GITOPS_ENABLED='true', CD_APPLY_ENABLED='true',
                        REDEPLOY_SERVICE='frontend', PYTHONPATH='fixture'), \
                patch('checks.subprocess.run') as run:
            checks.python('-m', 'unittest', 'discover')
            env = run.call_args.kwargs['env']
            self.assertEqual(env['PYTHONPATH'], 'fixture')
            self.assertFalse(set(env) & {'CD_GITOPS_ENABLED', 'CD_APPLY_ENABLED', 'REDEPLOY_SERVICE'})
            self.assertEqual(os.environ['CD_GITOPS_ENABLED'], 'true')
            checks.python('verify.py')
            self.assertIsNone(run.call_args.kwargs['env'])

    def test_all_control_files_are_bound_to_the_trusted_job_review(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(ci, 'ROOT', Path(folder)), \
                patch.dict(os.environ, CD_ARGOCD_REVIEWED_SHA256=''), \
                patch.object(sys, 'argv', ['ci.py', 'check-controls']):
            files = [ci.ROOT / name for name in ci.CONTROL_FILES]
            files[0].parent.mkdir(parents=True)
            with self.assertRaisesRegex(ValueError, 'Missing'):
                ci.main()
            for file in files:
                file.write_bytes(b'kind: fixture\n')
            with self.assertRaises(SystemExit) as held:
                ci.main()
            self.assertEqual(held.exception.code, 3)
            os.environ['CD_ARGOCD_REVIEWED_SHA256'] = ci.control_review(ci.ROOT)['sha256']
            for file in files:
                file.write_bytes(b'kind: fixture\r\n')
                ci.main()
                file.write_bytes(b'kind: changed\n')
                with self.assertRaises(SystemExit) as held:
                    ci.main()
                self.assertEqual(held.exception.code, 3)
                file.write_bytes(b'kind: fixture\n')

    def test_control_review_precedes_approval_and_gitops_write(self):
        cd = (HERE.parent / 'argocd/Jenkinsfile').read_text(encoding='utf8')
        self.assertLess(cd.index("pending + ' prepare'"), cd.index('ci.py check-controls'))
        self.assertLess(cd.index('ci.py check-controls'), cd.index('candidateReady = true'))
        self.assertLess(cd.index('candidateReady = true'), cd.index('discord_approval.py request'))
        self.assertLess(cd.index('discord_approval.py" verify'), cd.rindex('ci.py check-controls'))
        self.assertLess(cd.rindex('ci.py check-controls'), cd.index('withCredentials(bindings)'))
        config = (HERE.parent / 'argocd/config-review/Jenkinsfile').read_text(encoding='utf8')
        self.assertEqual(config.count('ci.py check-controls'), 1)
        self.assertLess(config.index('ci.py check-controls'), config.index('team5-gitops-main-write'))

    def test_cutover_rejects_overrides_and_unsafe_policy(self):
        original = (ci.ROOT / ci.CONTROL_FILES[0]).read_bytes()
        with tempfile.TemporaryDirectory() as folder, patch.object(ci, 'ROOT', Path(folder)):
            entry = ci.ROOT / ci.CONTROL_FILES[0]
            entry.parent.mkdir(parents=True)
            entry.write_bytes(original)
            docs = list(yaml.safe_load_all(original))
            checkout = ci.ROOT / 'repo'
            mapping = checkout / 'migration/ownership/sources.yaml'
            mapping.parent.mkdir(parents=True)
            sources = {doc['metadata']['name']: doc['spec']['source']['path'] for doc in docs}
            mapping.write_bytes(yaml.safe_dump(dict(applications=sources)).encode())
            with self.assertRaisesRegex(ValueError, 'Kustomize'):
                ci.validate_cutover(checkout)
            for path in sources.values():
                (checkout / path).mkdir(parents=True)
                (checkout / path / 'kustomization.yaml').write_bytes(b'resources: []')
            self.assertEqual(ci.validate_cutover(checkout), sources)
            for before, after in [(b'targetRevision: main', b'targetRevision: dev'),
                                  (b'prune: false', b'prune: true'),
                                  (b'selfHeal: false', b'enabled: false'),
                                  (b'path: apps/frontend', b'path: apps/frontend\n    kustomize: {}'),
                                  (b'FailOnSharedResource=true', b'FailOnSharedResource=false')]:
                entry.write_bytes(original.replace(before, after, 1))
                with self.assertRaisesRegex(ValueError, 'Unsafe'):
                    ci.validate_cutover(checkout)

    def test_gitops_and_deploy_credential_bindings(self):
        ci_job = (HERE / 'Jenkinsfile').read_text(encoding='utf8')
        deploy = (HERE.parent / 'argocd/Jenkinsfile').read_text(encoding='utf8')
        review = (HERE.parent / 'argocd/config-review/Jenkinsfile').read_text(encoding='utf8')
        for job, action in ((ci_job, 'read-main'), (review, 'read-review')):
            self.assertIn("string(credentialsId: 'team5-gitops-main-read-https', variable: 'GITOPS_READ_TOKEN')", job)
            self.assertIn(f"dispatcher/ci.py {action}'", job)
            self.assertNotIn('$GITOPS_READ_TOKEN', job)
        self.assertLess(ci_job.index("if (!trusted)"), ci_job.index("ci.py read-main"))
        for binding in ("sshUserPrivateKey(credentialsId: 'argocd-deploy-ssh'",
                        "file(credentialsId: 'argocd-deploy-known-hosts', variable: 'ARGO_SSH_HOST_KEYS'",
                        "string(credentialsId: 'team5-gitops-main-write', variable: 'GITOPS_TOKEN'"):
            self.assertNotIn(binding.split("'")[1], ci_job)
            for job in (deploy, review):
                self.assertEqual(job.count(binding), 1)
                self.assertLess(job.index('ci.py check-controls'), job.index(binding))

    def test_private_gitops_reads_are_scoped_and_redacted(self):
        token = 'offline-fixture-only'
        with patch.dict(os.environ, GIT_TRACE='1', GITOPS_TOKEN='unrelated'), patch('ci.subprocess.run') as run:
            os.environ.pop('GITOPS_READ_TOKEN', None)
            with self.assertRaisesRegex(ValueError, 'credential'):
                ci.fetch_gitops('read-main')
            run.assert_not_called()
            for action in ('read-main', 'read-review'):
                os.environ['GITOPS_READ_TOKEN'] = token
                run.return_value.returncode = 0
                with patch.object(sys, 'argv', ['ci.py', action]):
                    ci.main()
                cmd, args = run.call_args.args[0], run.call_args.kwargs
                self.assertNotIn(token, str(cmd))
                self.assertNotIn('GITOPS_READ_TOKEN', os.environ)
                self.assertEqual(args['env']['GITOPS_READ_TOKEN'], token)
                self.assertFalse(set(args['env']) & {'GIT_TRACE', 'GITOPS_TOKEN'})
                self.assertTrue(args['capture_output'])
                self.assertIn('http.followRedirects=false', cmd)
                self.assertIn(ci.GITOPS_URL, cmd)
                if action == 'read-main':
                    self.assertEqual(cmd[-3:], ['main', ci.GITOPS_URL, '.ci-gitops'])
                else:
                    self.assertEqual(cmd[-2:], ['+refs/heads/main:refs/remotes/origin/main',
                                                '+refs/heads/config-review:refs/remotes/origin/config-review'])
            run.return_value.returncode = 128
            run.return_value.stderr = token.encode()
            os.environ['GITOPS_READ_TOKEN'] = token
            with self.assertRaisesRegex(ValueError, 'GitOps read failed') as error:
                ci.fetch_gitops('read-main')
            self.assertNotIn(token, str(error.exception))

    def test_client_checksum_before_execution(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(sys, 'platform', 'linux'), \
                patch('checks.platform.machine', return_value='x86_64'), \
                patch('checks.subprocess.run') as download:
            binary = Path(folder) / 'kubectl'
            binary.write_bytes(b'corrupt')
            with self.assertRaisesRegex(SystemExit, 'SHA-256 mismatch'):
                checks.install_kubectl(folder)
            download.assert_called_once()
            command = download.call_args.args[0]
            self.assertEqual(command[-1], f'https://dl.k8s.io/release/{checks.KUBECTL_VERSION}/bin/linux/amd64/kubectl')
            self.assertEqual(command[command.index('--output') + 1], binary)
            binary.write_bytes(b'fixture')
            with patch.dict(checks.KUBECTL_SHA256, amd64=hashlib.sha256(b'fixture').hexdigest()):
                checks.install_kubectl(folder)
            if os.name == 'posix':
                self.assertEqual(binary.stat().st_mode & 0o777, 0o700)

    def test_manifest_only_prepares_client_but_empty_plan_does_not(self):
        plan = {'ci': {'checks': [], 'validate_manifests': []}, 'files': [], 'ignored': []}
        with patch.object(sys, 'argv', ['checks.py', '--install-kubectl']), patch.dict(os.environ), \
                patch.object(Path, 'read_text', side_effect=lambda **kw: json.dumps(plan)), \
                patch('checks.install_kubectl') as install, patch('checks.shutil.which') as which, \
                patch('checks.subprocess.run') as execute, patch('checks.run_suites') as suites:
            checks.main()
            install.assert_not_called()
            suites.assert_not_called()
            plan['ci']['validate_manifests'] = ['frontend']
            which.return_value = '/tools/kubectl'
            checks.main()
            install.assert_called_once()
            which.assert_called_once_with('kubectl', path=install.call_args.args[0])
            self.assertEqual(os.environ['PATH'].split(os.pathsep)[0], install.call_args.args[0])
            execute.assert_called_once_with(['/tools/kubectl', 'version', '--client'], check=True)
            suites.assert_called_once_with(set())

    def test_missing_local_client_fails_before_suites_without_download(self):
        plan = {'ci': {'checks': ['frontend']}, 'files': [], 'ignored': []}
        with patch.object(sys, 'argv', ['checks.py']), patch.object(Path, 'read_text', return_value=json.dumps(plan)), \
                patch('checks.shutil.which', return_value=None), patch('checks.install_kubectl') as install, \
                patch('checks.run_suites') as suites:
            with self.assertRaisesRegex(SystemExit, 'kubectl not found'):
                checks.main()
            install.assert_not_called()
            suites.assert_not_called()


class MonitoringReview(unittest.TestCase):
    def setUp(self):
        self.rules = detect_changes.load_rules()
        self.prefix = detect_changes.K8S
        self.dashboard = self.prefix + 'grafana/dashboards/overview.json'
        self.alert = self.prefix + 'prometheus/alertmanager-discord.yaml'
        self.cards = self.prefix + 'discord-notifier/embed/cards.py'
        self.web = 'web/store/cart.py'

    def prepare(self, *paths):
        plan = detect_changes.plan(paths, self.rules)
        plan.update(head=SHA, base='f' * 40)
        ci.assign_images(plan, SHA, ci.BuildRequest())
        with patch.object(ci, '_validated_gitops_checkout', return_value=('a' * 40, {})):
            ci.gitops_plan(plan, Path('fixture'))
        return plan

    def test_registered_settings_are_reviewed_separately_from_images(self):
        plan = self.prepare(self.web, self.cards, self.dashboard, self.alert)
        self.assertEqual(plan['gitops_separate_review'], {
            'monitoring': [self.dashboard, self.alert], 'discord-notifier': [self.cards]})
        self.assertEqual(plan['ci']['validate_manifests'], ['discord-notifier', 'monitoring'])
        self.assertEqual(plan['gitops_manual_review'], [])
        self.assertEqual(plan['cd_candidates']['manifests'], [])
        result = ci.candidate(plan, {'frontend': DIGEST}, True)
        web = self.prepare(self.web)
        self.assertEqual(result, ci.candidate(web, {'frontend': DIGEST}, True))
        self.assertEqual(result['images']['web']['targets'], ['frontend', 'cart-worker'])
        self.assertNotIn('gitops_separate_review', result)
        with self.assertRaisesRegex(ValueError, 'unpublished'):
            ci.candidate(plan, {'frontend': DIGEST}, False)
        plan['cd_candidates']['manifests'] = ['discord-notifier']
        with self.assertRaisesRegex(ValueError, 'Unexpected'):
            ci.candidate(plan, {'frontend': DIGEST}, True)

    def test_settings_only_create_no_candidate_file(self):
        plan = self.prepare(self.cards, self.dashboard, self.alert)
        self.assertFalse(plan['tags'])
        self.assertFalse(any(plan['cd_candidates'].values()))
        with tempfile.TemporaryDirectory() as tmp, patch.object(ci, 'OUT', Path(tmp)):
            (ci.OUT / 'plan.json').write_text(json.dumps(plan), encoding='utf8')
            with patch.object(sys, 'argv', ['ci.py', 'collect', '--publish', '--head', SHA]):
                ci.main()
            self.assertFalse((ci.OUT / 'candidate.json').exists())

    def test_new_and_unmanaged_files_still_block_mixed_release(self):
        for path in ('discord-notifier/other.py', 'grafana/dashboards/unknown.json',
                     'prometheus/new.yaml', 'ci-cd/jenkins.yaml', 'onprem/local.yaml'):
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, 'Separate'):
                self.prepare(self.web, self.alert, self.cards, self.prefix + path)
        plan = self.prepare(self.dashboard, 'unmapped_script.py')
        self.assertTrue(plan['review_required'])
        with self.assertRaisesRegex(ValueError, 'review-only'):
            ci.candidate(plan, {}, True)

    def test_files_must_exist_and_pending_manifests_still_need_review(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(ci, 'ROOT', Path(tmp)), \
                patch.object(ci, 'control_review', return_value={}):
            with self.assertRaisesRegex(ValueError, 'Missing'):
                self.prepare(self.web, self.cards)
        plan = self.prepare(self.cards)
        with patch.object(ci, '_validated_gitops_checkout', return_value=('a' * 40, {})):
            with self.assertRaisesRegex(ValueError, 'pending'):
                ci.gitops_plan(plan, Path('fixture'), {'manifests': ['discord-notifier']})

    def test_checks_render_both_consumers_of_shared_cards_and_fail_closed(self):
        plan = self.prepare(self.dashboard, self.cards, self.alert)
        with patch.object(sys, 'argv', ['checks.py']), patch('checks.validate_files') as validate, \
                patch.object(Path, 'read_text', return_value=json.dumps(plan)), \
                patch('checks.shutil.which', return_value='kubectl'), patch('checks.python'), \
                patch('checks.subprocess.run') as run, patch('checks.run_suites') as suites:
            checks.main()
            validate.assert_called_once_with({self.dashboard, self.cards, self.alert})
            calls = [call for call in run.call_args_list if 'kustomize' in call.args[0]]
            self.assertCountEqual([call.args[0][-1] for call in calls],
                                  [Path(self.prefix + n) for n in ('grafana', 'discord-notifier', 'prometheus')])
            self.assertTrue(all(c.kwargs['check'] and c.kwargs['stdout'] == subprocess.DEVNULL for c in calls))
            suites.reset_mock()
            run.side_effect = [None, subprocess.CalledProcessError(1, 'kubectl')]
            with self.assertRaises(subprocess.CalledProcessError):
                checks.main()
            suites.assert_not_called()

    def test_shared_card_change_alone_renders_prometheus_and_notifier(self):
        plan = self.prepare(self.cards)
        with patch('checks.subprocess.run') as run:
            checks.validate_monitoring('kubectl', {self.cards}, plan['gitops_separate_review'])
        self.assertCountEqual([c.args[0][-1] for c in run.call_args_list],
                              [Path(self.prefix + n) for n in ('discord-notifier', 'prometheus')])

    def test_review_rules_cannot_exempt_services_or_whole_directories(self):
        for name, path in [('frontend', 'frontend/deployment.yaml'), ('monitoring', 'grafana/'),
                           ('monitoring', 'grafana/*.json'), ('monitoring', 'grafana/../backend/api.yaml'),
                           ('discord-notifier', 'discord-notifier/run.sh')]:
            rules = dict(self.rules, gitops_separate_review={name: [path]})
            with self.subTest(path=path), patch.object(detect_changes.yaml, 'safe_load', return_value=rules):
                with self.assertRaisesRegex(ValueError, 'separate review|exact monitoring'):
                    detect_changes.load_rules()

    def test_all_registered_inputs_are_separate_and_redis_code_still_builds(self):
        registered = self.rules['gitops_separate_review']
        paths = [self.prefix + file for files in registered.values() for file in files]
        plan = self.prepare(*paths)
        expected = {name: sorted(self.prefix + file for file in files) for name, files in registered.items()}
        self.assertEqual(plan['gitops_separate_review'], expected)
        self.assertFalse(any(plan['cd_candidates'].values()))
        lag = self.prepare(self.alert, self.prefix + 'prometheus/redis_lag.py')
        self.assertEqual(set(lag['tags']), {'redis-consumer'})
        self.assertIn('monitoring', lag['ci']['checks'])
        self.assertEqual(lag['cd_candidates']['manifests'], [])

    def test_no_gitops_retains_the_original_manual_candidates(self):
        plan = detect_changes.plan([self.cards, self.alert, self.web], self.rules)
        self.assertEqual(plan['cd_candidates']['manifests'], ['discord-notifier', 'monitoring'])
        self.assertNotIn('gitops_separate_review', plan)


class Plans(unittest.TestCase):
    def add_layout(self, sources):
        for path in sources.values():
            (self.repo / path).mkdir(parents=True)
            (self.repo / path / 'kustomization.yaml').write_bytes(b'resources: []')
        self.git('add', 'apps', 'migration')

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.repo = Path(folder.name)
        self.git('init', '-q')
        self.base = self.commit('README.md')

    def git(self, *args):
        return subprocess.check_output(['git', '-c', 'user.name=CI', '-c', 'user.email=ci@example.invalid',
                                        *args], cwd=self.repo, text=True).strip()

    def commit(self, *files):
        for name in files:
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('fixture\n', encoding='utf8')
        self.git('add', '--', *files)
        self.git('commit', '-qm', 'fixture')
        return self.git('rev-parse', 'HEAD')

    def test_gitops_sources(self):
        head = self.commit('infra/srcs/kubernetes/frontend/deployment.yaml')
        plan = ci.prepare(self.repo, self.base, head)
        sources = {doc['metadata']['name']: doc['spec']['source']['path']
                   for doc in yaml.safe_load_all((HERE.parent / 'argocd/gitops-main.yaml').read_bytes())}
        mapping = self.repo / 'migration/ownership/sources.yaml'
        mapping.parent.mkdir(parents=True)
        mapping.write_text(yaml.safe_dump(dict(applications=sources)), encoding='utf8')
        self.add_layout(sources)
        self.git('commit', '-qm', 'sources')
        self.git('remote', 'add', 'origin', 'https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps.git')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'pending'):
            ci.gitops_plan(plan, self.repo, {'manifests': ['frontend']})
        self.assertEqual(ci.gitops_plan(plan, self.repo), self.repo / 'apps')
        self.assertEqual(plan['gitops_revision'], self.git('rev-parse', 'HEAD'))
        self.assertEqual(plan['gitops_validation_only'], ['frontend'])
        self.assertEqual(plan['ci']['validate_manifests'], ['frontend'])
        self.assertEqual(ci.candidate(plan, {}, True)['manifests'], [])
        mapping.write_text('applications: {}', encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'clean'):
            ci.gitops_plan(plan, self.repo)
        self.git('commit', '-qam', 'wrong paths')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'mapping'):
            ci.gitops_plan(plan, self.repo)

    def test_gitops_mixed(self):
        import json
        from detect_changes import load_rules, plan as detect_plan
        rules = load_rules()
        directory = self.repo / 'migration/ownership'
        directory.mkdir(parents=True)
        sources = {doc['metadata']['name']: doc['spec']['source']['path']
                   for doc in yaml.safe_load_all((HERE.parent / 'argocd/gitops-main.yaml').read_bytes())}
        (directory / 'sources.yaml').write_text(yaml.safe_dump(dict(applications=sources)), encoding='utf8')
        self.add_layout(sources)
        self.git('commit', '-qm', 'fixture')
        self.git('remote', 'add', 'origin', 'https://github.com/seonghyeonjo2/MLO01-FINAL-5TEAM-GitOps.git')
        self.git('update-ref', 'refs/remotes/origin/main', 'HEAD')
        head = self.git('rev-parse', 'HEAD')
        prefix = 'infra/srcs/kubernetes/'
        for path in ('frontend/deployment.yaml', 'backend/configmap.yaml', 'cloudflared/kustomization.yaml',
                     'airflow/components.yaml', 'redis-consumer/deployment.yaml'):
            with self.subTest(path=path):
                plan = detect_plan(['web/store/cart.py', prefix + path], rules)
                plan.update(head=head, base=self.base, tags={'frontend': f'{ci.REPO}:web-sha-{head[:7]}'})
                before = json.dumps(plan['ci'])
                ci.gitops_plan(plan, self.repo)
                self.assertEqual(json.dumps(plan['ci']), before)
                self.assertEqual(plan['gitops_validation_files'], {path.split('/')[0]: [prefix + path]})
                with tempfile.TemporaryDirectory() as tmp, patch.object(ci, 'OUT', Path(tmp)):
                    (ci.OUT / 'plan.json').write_text(json.dumps(plan), encoding='utf8')
                    (ci.OUT / 'frontend.digest').write_text(DIGEST, encoding='ascii')
                    with patch.object(sys, 'argv', ['ci.py', 'collect', '--publish', '--head', head]):
                        ci.main()
                    result = json.loads((ci.OUT / 'candidate.json').read_bytes())
                    self.assertEqual(result['gitops_revision'], head)
                    self.assertEqual(result['manifests'], [])
                    self.assertEqual(result['images'], {'web': dict(targets=['frontend', 'cart-worker'],
                                     image=plan['tags']['frontend'] + '@' + DIGEST)})
                plan['cd_candidates']['manifests'] = ['frontend']
                with self.assertRaisesRegex(ValueError, 'Unexpected'):
                    ci.candidate(plan, {'frontend': DIGEST}, True)
        for changes in ([], ['web/store/cart.py']):
            plan = detect_plan([*ci.CONTROL_FILES, *changes], rules)
            tags = {'frontend': f'{ci.REPO}:web-sha-{head[:7]}'} if changes else {}
            plan.update(head=head, base=self.base, tags=tags)
            ci.gitops_plan(plan, self.repo)
            self.assertEqual(plan['gitops_control_review']['changed'], sorted(ci.CONTROL_FILES))
            self.assertEqual(plan['ci']['validate_manifests'], ['argocd'])
            self.assertEqual(plan['gitops_manual_review'], [])
            result = ci.candidate(plan, dict.fromkeys(tags, DIGEST), True)
            self.assertEqual(result['manifests'], [])
            self.assertEqual(set(result['images']), {'web'} if changes else set())
            self.assertNotIn('gitops_control_review', result)
        for path in ('airflow/dags/example.py', 'ci-cd/jenkins.yaml', 'ci-cd/argocd/apps/backend.yaml'):
            plan = detect_plan(['web/store/cart.py', prefix + path, *ci.CONTROL_FILES], rules)
            plan['tags'] = {'frontend': 'web'}
            with self.assertRaisesRegex(ValueError, 'Separate'):
                ci.gitops_plan(plan, self.repo)
            plan = detect_plan([prefix + path], rules)
            plan['tags'] = {}
            ci.gitops_plan(plan, self.repo)
            self.assertTrue(plan['gitops_manual_review'])
            self.assertEqual(plan['cd_candidates']['manifests'], [])

    def test_gitops_pair(self):
        apps = self.repo / 'apps'
        with self.assertRaises(FileNotFoundError):
            ci.model_pair({'ml': 'new'}, apps=apps)
        for folder in ('airflow', 'backend'):
            (apps / folder).mkdir(parents=True)
        api = f'{ci.REPO}:api-sha-1111111@{DIGEST}'
        ml = f'{ci.REPO}:ml-train-sha-{SHA}@{DIGEST}'
        (apps / 'airflow/worker-release.yaml').write_text(
            yaml.safe_dump(dict(data=dict(gitCommit=SHA, image=ml))), encoding='utf8')
        spec = dict(containers=[dict(name='fastapi', image=api)])
        (apps / 'backend/deployment.yaml').write_text(
            yaml.safe_dump(dict(spec=dict(template=dict(spec=spec)))), encoding='utf8')
        self.assertEqual(ci.model_pair({'backend': 'new'}, apps=apps)['ml'], ml)
        self.assertEqual(ci.model_pair({'ml': 'new'}, apps=apps)['backend'], api)

    def test_multiple_merges_use_previous_success_and_keep_exact_targets(self):
        self.commit('web/store/views.py')
        head = self.commit('web/recommendation_api/main.py')
        plan = ci.prepare(self.repo, self.base, head)
        self.assertEqual(set(plan['tags']), {'frontend', 'backend'})
        release = ci.candidate(plan, dict.fromkeys(plan['tags'], DIGEST), True)
        self.assertEqual(release['commit'], head)
        self.assertEqual(release['images']['api']['targets'], ['backend'])
        self.assertEqual(release['images']['web']['image'], f'{ci.REPO}:web-sha-{head[:7]}@{DIGEST}')

    def test_two_check_only_builds_resume_at_latest_head_then_clear_after_publication(self):
        ledger = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(ledger)
        first = self.commit('web/store/cart.py')
        second = self.commit('web/recommendation_api/main.py')
        head = self.commit('mlops/replay_training.py')
        for number, before, rev in [(1, self.base, first), (2, first, second)]:
            self.git('checkout', '--detach', rev)
            plan = ci.prepare(self.repo, before, rev)
            self.assertEqual(len(plan['tags']), 1)
            (root / 'plan.json').write_text(json.dumps(plan), encoding='utf8')
            with patch.object(success, 'ROOT', root), patch.object(success, 'OUT', root), \
                    patch.object(success, 'require_mount'), patch.object(sys, 'argv', ['success.py', 'ci-defer']), \
                    patch.dict(os.environ, CI_REVISION=rev, BUILD_NUMBER=str(number)):
                success.main()
            self.assertFalse((root / 'candidate.json').exists())
            self.assertFalse((root / 'ci-success.json').exists())
        pending = json.loads((root / 'ci-unpublished.json').read_bytes())
        self.assertEqual(set(pending), {'frontend', 'cart-worker', 'backend'})
        self.assertEqual(success.read(root / 'success.json', 'ci')['services'], {})
        self.assertFalse(success.undeployed(root, root / 'cd', head, set())['images'])
        self.git('checkout', '--detach', head)
        out = root / 'new'
        with patch.object(ci, 'ROOT', self.repo), patch.object(ci, 'OUT', out), \
                patch.object(success, 'ROOT', root), patch.object(success, 'require_mount') as mount, \
                patch.object(sys, 'argv', ['ci.py', 'plan', '--base', second, '--head', head, '--resume-unpublished']):
            ci.main()
            mount.assert_called_once_with()
        resumed = json.loads((out / 'plan.json').read_bytes())
        self.assertEqual(resumed['resumed_publications'], pending)
        self.assertEqual(set(resumed['tags']), {'frontend', 'backend', 'ml'})
        self.assertEqual(set(resumed['ci']['checks']), {'frontend', 'backend', 'ml'})
        self.assertEqual(set(resumed['model_pair']), {'backend', 'ml'})
        self.assertEqual(resumed['tags']['frontend'], f'{ci.REPO}:web-sha-{head[:7]}')
        with self.assertRaisesRegex(ValueError, 'Missing'):
            ci.candidate(resumed, {'frontend': DIGEST}, True)
        self.assertEqual(success.read(root / 'success.json', 'ci')['unpublished'], pending)
        candidate = ci.candidate(resumed, dict.fromkeys(resumed['tags'], DIGEST), True)
        data = success.update(root, 'ci', 3, success.published(candidate))
        self.assertEqual(data['unpublished'], {})
        self.assertTrue(all(item['commit'] == head for item in data['services'].values()))
        self.assertEqual(ci.prepare(self.repo, head, head, unpublished=data['unpublished'])['tags'], {})

    def test_publication_backlog_on_unchanged_source_preserves_carry_and_review(self):
        pending = {'frontend': dict(role='web', commit=self.base, build=1)}
        head = self.commit('docs/next.md')
        carry = dict(commit=head, images={'api': ['backend'], 'web': ['frontend']}, manifests=[],
                     published={role: f'{ci.REPO}:{role}-sha-{head[:7]}@{DIGEST}' for role in ('api', 'web')})
        for base in (self.base, head):
            result = ci.prepare(self.repo, base, head, carry=carry, unpublished=pending)
            self.assertEqual(result['ci']['builds'], {'backend': 'api', 'frontend': 'web'})
            self.assertEqual(result['reused'], {'backend': carry['published']['api']})
        invalid = {'feedback-bronze-1216': dict(role='spark-stream', commit=self.base, build=1)}
        with self.assertRaisesRegex(ValueError, 'Pending image targets'):
            ci.prepare(self.repo, self.base, head, unpublished=invalid)
        unknown = self.commit('unexpected.file')
        for base in (head, None):
            result = ci.prepare(self.repo, base, unknown, unpublished=pending)
            self.assertTrue(result['review_required'])
            with self.assertRaisesRegex(ValueError, 'review-only'):
                ci.candidate(result, {}, True)
            with self.assertRaisesRegex(ValueError, 'normal plan'):
                success.deferred_images(result, unknown)


    def test_carried_roles_are_built_again_on_a_new_commit_and_same_commit_receipts_are_reused(self):
        first = self.commit('web/recommendation_api/main.py',
                            'infra/srcs/kubernetes/frontend/deployment.yaml')
        head = self.commit('docs/next.md')
        carry = dict(commit=first, images={'api': ['backend']},
                     manifests=['frontend'], published={'api': f'{ci.REPO}:api-sha-{first[:7]}@{DIGEST}'})
        plan = ci.prepare(self.repo, first, head, carry=carry)
        self.assertEqual(plan['reused'], {})
        self.assertEqual(plan['ci']['builds'], {'backend': 'api'})
        self.assertEqual(plan['validate_carried_manifests'], ['infra/srcs/kubernetes/frontend/deployment.yaml'])
        release = ci.candidate(plan, {'backend': DIGEST}, True)
        self.assertEqual(release['commit'], head)
        self.assertEqual(release['manifests'], ['frontend'])
        self.assertEqual(release['images']['api']['image'], f'{ci.REPO}:api-sha-{head[:7]}@{DIGEST}')
        self.git('checkout', '--detach', first)
        same_head = ci.prepare(self.repo, first, first, carry=carry)
        self.assertEqual(same_head['reused'], {'backend': carry['published']['api']})
        bad = dict(carry, published={'api': release['images']['api']['image']})
        with self.assertRaisesRegex(ValueError, 'verified receipt'):
            ci.prepare(self.repo, first, first, carry=bad)

    def test_dequeued_retry_reads_newer_ledger_and_collects_without_rebuilding(self):
        head = self.commit('web/recommendation_api/main.py')
        carry = dict(commit=head, images={'api': ['backend']}, manifests=[], published={})
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        request = folder / 'carry.json'
        request.write_text(json.dumps(carry))
        image = f'{ci.REPO}:api-sha-{head[:7]}@{DIGEST}'
        success.update(folder, 'ci', 100, {'backend': success.receipt(head, image, 'api')})
        out = folder / 'out'
        with patch.object(ci, 'ROOT', self.repo), patch.object(ci, 'OUT', out), \
                patch.object(success, 'ROOT', folder), patch.object(success, 'require_mount'), \
                patch.object(sys, 'argv', ['ci.py', 'plan', '--base', head, '--head', head,
                                           '--carry', str(request), '--resume-unpublished']):
            ci.main()
            self.assertEqual((out / 'builds').read_text(), '')
            self.assertEqual((out / 'reuse-backend').read_text(), DIGEST)
            self.assertEqual((out / 'leaders').read_text(), 'backend')
            self.assertIn('backend', (out / 'checks').read_text())
            with patch.object(sys, 'argv', ['ci.py', 'collect', '--publish', '--head', head]):
                ci.main()
        recorded = json.loads((out / 'candidate.json').read_text())
        self.assertEqual(recorded['images'], {'api': dict(image=image, targets=['backend'])})

    def test_refresh_keeps_scope_and_rejects_conflicting_receipts(self):
        head = self.base
        image = f'{ci.REPO}:web-sha-{head[:7]}@{DIGEST}'
        row = success.receipt(head, image, 'web')
        ledger = dict(services={'frontend': row, 'cart-worker': row})
        carry = dict(commit=head, images={'web': ['frontend', 'cart-worker']}, manifests=[], published={})
        plan = ci.prepare(self.repo, head, head, carry=carry)
        ci.refresh_reuse(plan, dict(services={'frontend': row}))
        self.assertFalse(plan['reused'])
        ci.refresh_reuse(plan, ledger)
        self.assertEqual(plan['reused'], {'frontend': image})
        other = image.replace(DIGEST, 'sha256:' + 'c'*64)
        with self.assertRaisesRegex(ValueError, 'differs'):
            ci.refresh_reuse(dict(plan, reused={'frontend': other}), ledger)
        with self.assertRaisesRegex(ValueError, 'Conflicting'):
            ci.refresh_reuse(plan, dict(services={'frontend': row, 'cart-worker': dict(row, image=other)}))
        for extra in [dict(full=True), dict(resumed_publications={'frontend': {'role': 'web'}})]:
            fresh = dict(plan, reused={}, **extra)
            ci.refresh_reuse(fresh, ledger)
            self.assertFalse(fresh['reused'])

    def test_carried_optional_target_cannot_silently_disappear(self):
        carry = dict(commit=self.base, images={'spark-stream': ['spark', 'delta', 'feedback-bronze-1216']},
                     manifests=[], published={})
        with self.assertRaisesRegex(ValueError, 'Pending image targets'):
            ci.prepare(self.repo, self.base, self.base, carry=carry)

    def test_optional_feedback_follows_the_selected_commit_including_full_builds(self):
        path = 'infra/srcs/kubernetes/feedback/deployment.yaml'
        target = 'feedback-bronze-1216'
        first = self.commit('data-pipeline/data06/feedback.py')
        local_file = self.repo / path
        local_file.parent.mkdir(parents=True)
        local_file.write_text('untracked', encoding='utf8')
        for full in (False, True):
            plan = ci.prepare(self.repo, self.base, first, full=full)
            self.assertEqual(plan['cd_candidates']['images']['spark-stream'], ['spark', 'delta'])

        merged = self.commit(path, 'infra/srcs/kubernetes/feedback/kustomization.yaml')
        config_only = ci.prepare(self.repo, first, merged)
        self.assertEqual(config_only['ci'], {'checks': ['spark'], 'builds': {},
                                            'validate_manifests': [target]})
        self.assertEqual(ci.candidate(config_only, {}, True)['manifests'], [target])

        next_head = self.commit('data-pipeline/data06/feedback_storage.py')
        # The committed tree is authoritative even with local files missing.
        local_file.unlink()
        for full in (False, True):
            plan = ci.prepare(self.repo, merged, next_head, full=full)
            result = ci.candidate(plan, dict.fromkeys(plan['tags'], DIGEST), True)
            self.assertEqual(result['images']['spark-stream'], {
                'image': f'{ci.REPO}:spark-stream-sha-{next_head[:7]}@{DIGEST}',
                'targets': ['spark', 'delta', target],
            })
            self.assertNotIn(target, plan['ci']['builds'])
            self.assertEqual(result['manifests'], [])

        self.git('add', '-u', '--', path)
        deleted = self.commit('data-pipeline/data06/stream.py')
        plan = ci.prepare(self.repo, next_head, deleted)
        self.assertEqual(plan['cd_candidates']['images']['spark-stream'], ['spark', 'delta'])
        self.assertNotIn(target, plan['cd_candidates']['manifests'])

    def test_missing_baseline_or_unknown_file_never_publishes(self):
        head = self.commit('unmapped/new.py')
        for base in (None, self.base):
            plan = ci.prepare(self.repo, base, head, full=True)
            self.assertEqual(set(plan['tags']), ci.PIPELINES)
            self.assertTrue(plan['review_required'])
            with self.assertRaises(ValueError):
                ci.candidate(plan, dict.fromkeys(plan['tags'], DIGEST), True)

    def test_daily_controller_has_its_own_image_and_minimal_pod(self):
        head = self.commit('mlops/replay_daily.py')
        plan = ci.prepare(self.repo, self.base, head)
        self.assertEqual(plan['ci']['builds'], {'airflow-task': 'airflow-task'})
        result = ci.candidate(plan, {'airflow-task': DIGEST}, True)
        release = ci.task_release(result)
        self.assertEqual(release['metadata'], {'name': 'airflow-task-release', 'namespace': 'default'})
        spec = yaml.safe_load(release['data']['daily-task.yaml'])['spec']
        base, = spec['containers']
        self.assertEqual(base['name'], 'base')
        self.assertEqual(base['image'], f'{ci.REPO}:airflow-task-sha-{head[:7]}@{DIGEST}')
        self.assertFalse(spec['automountServiceAccountToken'])
        self.assertNotIn('envFrom', base)
        self.assertNotIn('ML_TRAINING_GIT_COMMIT', str(spec))
        self.assertNotIn('recommendation-token', str(spec))
        self.assertNotIn('REC_POSTGRES_DSN', str(spec))
        mounts = {v['name']: v for v in spec['volumes']}
        self.assertEqual(mounts['dags']['configMap']['items'],
                         [{'key': 'replay_automation.py', 'path': 'replay_automation.py'}])
        configs = yaml.safe_load_all((HERE.parents[1] / 'airflow/components.yaml').read_bytes())
        objects = {o['metadata']['name']: o for o in configs if o['kind'] in {'ConfigMap', 'Deployment'}}
        for env in base['env']:
            ref = env['valueFrom'].get('configMapKeyRef')
            if ref:
                self.assertIn(ref['key'], objects[ref['name']]['data'])
        volumes = objects['airflow']['spec']['template']['spec']['volumes']
        executor, = [v for v in volumes if v['name'] == 'executor']
        ml, daily = [s['configMap'] for s in executor['projected']['sources']]
        self.assertEqual(ml['name'], 'airflow-executor')
        self.assertEqual(daily['name'], release['metadata']['name'])
        self.assertEqual(daily['items'], [{'key': 'daily-task.yaml', 'path': 'daily-task.yaml'}])
        entry = result['images']['airflow-task']
        for wrong in [base['image'].replace('airflow-task-', 'ml-train-'),
                      base['image'].split('@')[0], base['image'][:-1]]:
            with patch.dict(entry, image=wrong), self.assertRaises(ValueError):
                ci.task_release(result)
        with patch.dict(entry, targets=['airflow-worker-release']), self.assertRaises(ValueError):
            ci.task_release(result)

    def test_replay_clock_is_shared_but_training_and_daily_logic_are_not(self):
        head = self.commit('mlops/replay_clock.py')
        plan = ci.prepare(self.repo, self.base, head)
        self.assertEqual(set(plan['tags']), {'airflow-task', 'ml'})
        self.assertEqual(plan['cd_candidates']['images'], {
            'airflow-task': ['airflow-task-release'], 'ml-train': ['airflow-worker-release']})
        next_head = self.commit('mlops/replay_training.py')
        self.assertEqual(set(ci.prepare(self.repo, head, next_head)['tags']), {'ml'})

    def test_full_build_and_shared_ml_tag(self):
        plan = ci.prepare(self.repo, self.base, self.base, full=True)
        self.assertEqual(len(plan['tags']), 11)
        self.assertEqual(plan['tags']['ml'], f'{ci.REPO}:ml-train-sha-{self.base}')
        self.assertEqual(plan['cd_candidates']['images']['data06'], ['redis-consumer', 'replay'])

    def test_docs_tests_and_yaml_do_not_build_or_use_credentials(self):
        head = self.commit('guide.md', 'web/store/test_shop.py', 'infra/srcs/kubernetes/backend/deployment.yaml')
        plan = ci.prepare(self.repo, self.base, head)
        self.assertEqual(plan['tags'], {})
        self.assertEqual(plan['ci']['checks'], ['frontend'])
        self.assertEqual(ci.candidate(plan, {}, True)['manifests'], ['backend'])

    def test_wrong_checkout_incomplete_or_malformed_receipts_block_release(self):
        head = self.commit('web/store/cart.py')
        with self.assertRaises(ValueError):
            ci.prepare(self.repo, self.base, self.base)
        plan = ci.prepare(self.repo, self.base, head)
        for receipts in ({}, {'frontend': 'bad'}, {'ml': DIGEST}):
            with self.assertRaises(ValueError):
                ci.candidate(plan, receipts, True)
        with self.assertRaises(ValueError):
            ci.candidate(plan, {'frontend': DIGEST}, False)

    def test_reject_invalid_manifest(self):
        bad = self.repo / 'invalid.yaml'
        bad.write_text('invalid: [', encoding='utf8')
        with self.assertRaises(yaml.YAMLError):
            validate_files([str(bad)])

    def test_single_poller_and_no_deployment_access(self):
        for job in ('frontend', 'backend', 'ml', 'dispatcher'):
            text = (HERE.parent / job / 'Jenkinsfile').read_text(encoding='utf8')
            self.assertEqual(text.count('pollSCM('), int(job == 'dispatcher'))
            self.assertNotIn('deploy-image.sh', text)
            self.assertNotIn('argocd-deploy', text)
            self.assertEqual('dockerhub-push' in text, job == 'dispatcher')
        self.assertEqual(text.count('checkout scm'), 1)
        self.assertEqual(text.count('checks.py --install-kubectl'), 1)
        self.assertIn('GIT_PREVIOUS_SUCCESSFUL_COMMIT', text)
        self.assertIn("mode == 'normal'", text)
        self.assertIn("revision.GIT_BRANCH == 'origin/dev'", text)
        self.assertIn('publish = trusted &&', text)
        self.assertLess(text.index('if (!trusted)'), text.index('dockerhub-pull'))
        self.assertLess(text.index('build-image.sh'), text.index('dockerhub-push'))
        self.assertLess(text.index('publish.sh'), text.index('ci.py collect'))
        self.assertFalse(yaml.safe_load((HERE / 'plan-agent.yaml').read_text())['spec']['automountServiceAccountToken'])


# The shell runs inside an isolated PATH. No real registry or Docker daemon is needed.
FAKE = """#!/bin/sh
set -eu
echo "$1" >> trace
case "$1" in
  info) exit 0 ;;
  image)
    case "$4" in
      *Labels*) if [ "$MODE" = wrongsha ]; then echo wrong; else echo "$SHA"; fi ;;
      *RepoDigests*) echo "seonghyeonjo2/final-project@$DIGEST" ;;
      *) if [ "$MODE" = conflict ] && [ -f pulled ]; then echo different; else echo tested; fi ;;
    esac ;;
  login) read -r secret || [ "$secret" = dummy ] ;;
  pull)
    if [ "$MODE" = missing ] && [ ! -f pushed ]; then echo 'manifest unknown' >&2; exit 1; fi
    if [ "$MODE" = denied ]; then echo 'unauthorized' >&2; exit 1; fi
    echo "Digest: $DIGEST"; touch pulled ;;
  push) touch pushed ;;
  *) exit 2 ;;
esac
"""


class RedisImageTests(unittest.TestCase):
    def test_redis_isolation_cleanup_and_exit_status(self):
        smoke = (HERE / 'smoke.sh').read_text(encoding='utf8')
        self.assertIn('sh "$(dirname "$0")/redis-tests.sh" "$id"', smoke)
        shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else 'sh'
        for stage, expected in [('success', 0), ('start', 7), ('identity', 1), ('suite', 8)]:
            with self.subTest(stage=stage), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                (root / 'data-pipeline/tests').mkdir(parents=True)
                runner = root / 'infra/srcs/kubernetes/ci-cd/dispatcher/data_checks.py'
                runner.parent.mkdir(parents=True)
                runner.touch()
                fake = root / 'docker'
                fake.write_text("""#!/bin/sh
echo "$@" >> trace
case "$1" in
    create) echo disposable ;;
    start) if [ "$STAGE" = start ]; then exit 7; fi ;;
    exec)
        case "$*" in
            *ping) echo PONG ;;
            *info*) if [ "$STAGE" != identity ]; then echo "run_id:$SHA"; fi ;;
        esac ;;
    run) cat >/dev/null; if [ "$STAGE" = suite ]; then exit 8; fi ;;
    rm) exit 0 ;;
    *) exit 90 ;;
esac
""", encoding='utf8', newline='\n')
                fake.chmod(0o700)
                (root / 'redis-tests.sh').write_text((HERE / 'redis-tests.sh').read_text(encoding='utf8'),
                                                     encoding='utf8', newline='\n')
                result = subprocess.run([shell, '-c', 'PATH="$PWD:/usr/bin:/bin"; export PATH; '
                                         'test "$(command -v docker)" = "$PWD/docker" || exit 99; '
                                         'sh redis-tests.sh candidate-id'], cwd=root, timeout=45,
                                        env=dict(os.environ, STAGE=stage, SHA=SHA), capture_output=True, text=True)
                self.assertEqual(result.returncode, expected, result.stderr)
                trace = (root / 'trace').read_text()
                self.assertIn('create --network none --tmpfs /data redis@sha256:', trace)
                self.assertIn('--bind 127.0.0.1', trace)
                self.assertTrue(trace.rstrip().endswith('rm -fv disposable'))
                if stage in ('success', 'suite'):
                    self.assertIn('--network container:disposable', trace)
                    self.assertIn('CI_DISPOSABLE_REDIS_ID=' + SHA, trace)
                    self.assertIn('--entrypoint sh candidate-id', trace)
                else:
                    self.assertNotIn('run --rm', trace)


class PublishTests(unittest.TestCase):
    def attempt(self, mode, tag=None, *, tested="tested", check=False, digest=DIGEST):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            fake = root / 'docker'
            fake.write_text(FAKE, encoding='utf8', newline='\n')
            fake.chmod(0o700)
            shutil.copyfile(HERE / 'publish.sh', root / 'publish.sh')
            shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else 'sh'
            result = subprocess.run([shell, '-c', 'PATH="$PWD:/usr/bin:/bin"; export PATH; '
                                      'test "$(command -v docker)" = "$PWD/docker" || exit 99; '
                                      'sh publish.sh "$TAG" "$SHA" "$TESTED" ' + (check if isinstance(check, str) else '--check-only' if check else '')], cwd=root,
                                    env=dict(os.environ, MODE=mode, SHA=SHA, DIGEST=digest, TESTED=tested,
                                             DOCKERHUB_USERNAME='fixture', DOCKERHUB_TOKEN='dummy',
                                             PULL_USER='reader', PULL_TOKEN='dummy',
                                             TAG=tag or f'{ci.REPO}:web-sha-{SHA[:7]}'),
                                    capture_output=True, text=True)
            self.assertNotEqual(result.returncode, 99)
            self.assertNotIn('dummy', result.stdout + result.stderr)
            trace = root / 'trace'
            return result, trace.read_text().splitlines() if trace.exists() else []

    def test_verified_reuse_never_pushes(self):
        for mode, expected in [('existing', DIGEST), ('denied', DIGEST), ('missing', DIGEST),
                               ('wrongsha', DIGEST), ('existing', 'sha256:' + 'c'*64)]:
            with self.subTest(mode=mode, expected=expected):
                result, calls = self.attempt(mode, tested=expected, check='--verify-reuse')
                self.assertEqual(result.returncode == 0, mode == 'existing' and expected == DIGEST, result.stderr)
                self.assertNotIn('push', calls)
        job = (HERE / 'Jenkinsfile').read_text(encoding='utf8')
        self.assertLess(job.index('--verify-reuse'), job.index('dockerhub-push'))
        self.assertIn('!leaders && !(publish && reused)', job)

    def test_batch_preflight_blocks_every_push_on_last_mismatch(self):
        commands = []
        for role, tested in [('web', 'tested'), ('api', 'tested'), ('data06', 'changed')]:
            result, calls = self.attempt('missing', f'{ci.REPO}:{role}-sha-{SHA[:7]}',
                                         tested=tested, check=True)
            commands.extend(calls)
            self.assertEqual(result.returncode == 0, tested == 'tested')
            self.assertFalse(result.stdout)
        self.assertEqual(commands, ['image'] * 5)

    def test_changed_tag_after_preflight_cannot_publish(self):
        for tested in ('', 'changed'):
            result, commands = self.attempt('missing', tested=tested)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(commands, ['image'])

    def test_per_service_gate_precedes_credentials(self):
        job = (HERE / 'Jenkinsfile').read_text(encoding='utf8')
        checks = job.index('for (leader in scheduled)')
        gate = job.index('if (publish && ready)')
        preflight = job.index('--check-only')
        login = job.index('dockerhub-push')
        self.assertLess(checks, job.index('verified[target] = sh'))
        self.assertLess(job.index('modelPairChecked = true'), gate)
        self.assertLess(gate, job.index('if (!verified[target])'))
        self.assertLess(gate, preflight)
        self.assertLess(preflight, login)
        self.assertIn('for (target in ready - reused)', job[gate:login])
        self.assertEqual(job.count('dockerhub-push'), 1)
        self.assertLess(login, job.index('ci.py collect'))
        self.assertIn('!verified.keySet().containsAll(expected)', job)
        self.assertIn("dir(\"check-", job)
        self.assertNotIn('podTemplate(', job[checks:login])
        self.assertNotIn('node(POD_LABEL)', job[checks:login])
        pod = yaml.safe_load((HERE / 'batch-agent.yaml').read_bytes())['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual([v['name'] for v in pod['volumes']], ['docker-data'])
        self.assertEqual(pod['volumes'][0], {
            'name': 'docker-data',
            'persistentVolumeClaim': {'claimName': 'team5-jenkins-build'},
        })
        self.assertIn("pods[kind]", job)
        self.assertEqual(job.count("'dispatcher/batch-agent'"), 2)

    def test_batch_storage_binding(self):
        pv, pvc = yaml.safe_load_all((HERE / 'build-storage.yaml').read_bytes())
        pod = yaml.safe_load((HERE / 'batch-agent.yaml').read_bytes())['spec']
        self.assertEqual([pv['kind'], pvc['kind']], ['PersistentVolume', 'PersistentVolumeClaim'])
        claim = pod['volumes'][0]['persistentVolumeClaim']['claimName']
        self.assertEqual(pvc['metadata'], {'namespace': 'ci-cd', 'name': claim})
        self.assertEqual(pv['spec']['claimRef'], pvc['metadata'])
        self.assertEqual(pvc['spec']['volumeName'], pv['metadata']['name'])
        for spec in (pv['spec'], pvc['spec']):
            self.assertEqual(spec['storageClassName'], '')
            self.assertEqual(spec['volumeMode'], 'Filesystem')
            self.assertEqual(spec['accessModes'], ['ReadWriteOnce'])
        self.assertEqual(pv['spec']['capacity'], {'storage': '50Gi'})
        self.assertEqual(pvc['spec']['resources']['requests'], pv['spec']['capacity'])
        self.assertEqual(pv['spec']['persistentVolumeReclaimPolicy'], 'Retain')
        self.assertEqual(pv['spec']['local']['path'], '/mnt/jenkins-build/docker-data')
        terms = pv['spec']['nodeAffinity']['required']['nodeSelectorTerms']
        self.assertEqual(terms, [{'matchExpressions': [
            {'key': 'kubernetes.io/hostname', 'operator': 'In', 'values': ['k8s-04']},
        ]}])
        docker = next(c for c in pod['containers'] if c['name'] == 'docker')
        self.assertEqual(docker['volumeMounts'], [{'name': 'docker-data', 'mountPath': '/var/lib/docker'}])
        self.assertFalse(any(c.get('volumeMounts') for c in pod['containers'] if c['name'] != 'docker'))
        start = docker['args'][0]
        self.assertLess(start.index('exit 1'), start.index('exec dockerd-entrypoint.sh'))
        self.assertIn('/var/lib/docker/.team5-jenkins-build', start)
        self.assertIn('disableConcurrentBuilds()', (HERE / 'Jenkinsfile').read_text(encoding='utf-8'))

    def test_full_batch_receipts_and_success_ledger(self):
        paths = {'infra/srcs/kubernetes/feedback/deployment.yaml'}
        plan = detect_changes.plan([], detect_changes.load_rules(), full=True, present=paths)
        plan.update(head=SHA, base='b' * 40)
        with patch.object(subprocess, 'check_output', return_value=SHA), \
                patch.object(detect_changes, 'detect', return_value=plan):
            plan = ci.prepare(ci.ROOT, plan['base'], SHA, full=True)
        self.assertEqual(set(plan['tags']), ci.PIPELINES)
        for tag in plan['tags'].values():
            result, commands = self.attempt('missing', tag, check=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(commands, ['image', 'image'])
        receipts = {}
        for job, tag in plan['tags'].items():
            digest = 'sha256:' + hashlib.sha256(tag.encode()).hexdigest()
            result, commands = self.attempt('missing', tag, digest=digest)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(commands.count('push'), 1)
            self.assertEqual(result.stdout.strip(), digest)
            receipts[job] = result.stdout.strip()
        with self.assertRaises(ValueError):
            ci.candidate(plan, receipts, False)
        with self.assertRaises(ValueError):
            ci.candidate(plan, dict(list(receipts.items())[:-1]), True)
        candidate = ci.candidate(plan, receipts, True)
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            success.update(root, 'ci', 1, success.published(candidate))
            records = success.read(root / 'success.json', 'ci')['services']
            self.assertIn('feedback-bronze-1216', records)
            for job, role in plan['ci']['builds'].items():
                for target in plan['cd_candidates']['images'][role]:
                    self.assertEqual(records[target]['digest'], receipts[job])
                    self.assertEqual(records[target]['commit'], SHA)

    def test_dedicated_worker_tag(self):
        result, commands = self.attempt('missing', f'{ci.REPO}:conversion-worker-sha-{SHA[:7]}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), DIGEST)
        self.assertEqual(commands.count('push'), 1)

    def test_first_publish_and_read_back(self):
        result, commands = self.attempt('missing')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), DIGEST)
        self.assertEqual(commands.count('push'), 1)
        self.assertEqual(commands.count('pull'), 2)

    def test_existing_verified_image_is_reused(self):
        result, commands = self.attempt('exists', f'{ci.REPO}:ml-train-sha-{SHA}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn('push', commands)
        self.assertEqual(result.stdout.strip(), DIGEST)

    def test_wrong_image_or_auth_failure_never_pushes(self):
        for mode in ('conflict', 'denied'):
            result, commands = self.attempt(mode)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn('pull', commands)
            self.assertNotIn('push', commands)

    def test_publish_daily_controller_receipt(self):
        result, commands = self.attempt('missing', f'{ci.REPO}:airflow-task-sha-{SHA[:7]}')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), DIGEST)
        self.assertEqual(commands.count('push'), 1)

    def test_wrong_tag_blocked_before_login(self):
        for tag in ('other/app:web-sha-1234567', f'{ci.REPO}:web-sha-7654321', f'{ci.REPO}:latest'):
            result, commands = self.attempt('missing', tag)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(commands)
