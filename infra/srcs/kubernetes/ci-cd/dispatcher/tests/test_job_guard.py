"""Suspension is only safe with a live resume guard and a drained Job."""
import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml
from test_release import ARGO
import policy_checks
import stream_guard


def listing(*items):
    return dict(kind='List', metadata={}, items=list(items))


def paused(name, *args):
    template = dict(spec=dict(containers=[dict(args=list(args))]))
    return dict(kind='Job', metadata=dict(name=name, uid=name + '-uid', namespace='default'),
                spec=dict(suspend=True, template=template),
                status=dict(conditions=[dict(type='Suspended', status='True')]))


def inventory():
    _, *objects = yaml.safe_load_all((ARGO / 'release-lock.yaml').read_bytes())
    for obj in objects:
        obj['metadata'].update(uid=obj['metadata']['name'], generation=2)
        if obj['kind'] == 'ValidatingAdmissionPolicy':
            obj['status'] = dict(observedGeneration=2, typeChecking={})
            match = obj['spec']['matchConstraints']
            match.update(matchPolicy='Equivalent', objectSelector={}, namespaceSelector={})
            match['resourceRules'][0]['scope'] = '*'
    return dict(policies=listing(*objects[:4]), pods=listing())


class SuspendedJobs(unittest.TestCase):
    def setUp(self):
        self.job = paused('day-close-a')
        self.jobs = listing(self.job)
        self.guard = inventory()
        self.policy, self.binding, self.redis, self.redis_binding = self.guard['policies']['items']
        self.cd = Mock()
        self.cd.get.side_effect = self.read

    def read(self, *args):
        if args == ('jobs',):
            return self.jobs
        if args == ('pods',):
            return self.guard['pods']
        return self.guard['policies']

    def idle(self, scope='pipeline'):
        return policy_checks.lock_activity(self.cd, scope)[scope + '_idle']

    def test_all_four_suspended_jobs_are_idle_only_with_resume_protection(self):
        self.jobs = listing(self.job, paused('old-producer', '--replay-run-id'),
                            paused('old-requests', '/data/replay/a'), paused('old-online', '/data/replay/b'))
        self.assertTrue(stream_guard.active(self.jobs['items']))
        self.assertTrue(self.idle())
        policy_checks.check_lock_activity(self.cd, ('pipeline',))
        rule = self.policy['spec']['matchConstraints']['resourceRules'][0]
        rule['operations'] = ['CREATE']
        self.assertFalse(self.idle())
        with self.assertRaises(policy_checks.Deferred):
            policy_checks.check_lock_activity(self.cd, ('pipeline',))

    def test_separate_redis_scope(self):
        self.jobs = listing(paused('redis-db0-recovery-a'))
        self.assertTrue(self.idle('redis'))
        self.redis_binding['spec']['validationActions'] = ['Warn']
        self.assertFalse(self.idle('redis'))
        self.assertTrue(self.idle('pipeline'))

    def test_unrelated_or_finished_jobs_need_no_new_reads(self):
        self.job['status']['conditions'] = [dict(type='Complete', status='True')]
        self.jobs['items'].append(paused('unrelated'))
        self.assertTrue(self.idle())
        self.cd.get.assert_called_once_with('jobs')

    def test_requested_suspension_or_resumed_job_must_wait(self):
        with patch.dict(self.job['spec'], suspend=False):
            self.assertFalse(self.idle())
        for state in ([], [dict(type='Suspended', status='False')]):
            with patch.dict(self.job['status'], conditions=state):
                self.assertFalse(self.idle())
        with patch.dict(self.job['metadata'], deletionTimestamp='now'):
            self.assertFalse(self.idle())
        for field in ('active', 'ready', 'terminating'):
            with patch.dict(self.job['status'], {field: 1}):
                self.assertFalse(self.idle())

    def test_jobs_are_rechecked_after_the_lock(self):
        self.assertTrue(self.idle())
        self.jobs['items'].append(paused('replay-b'))
        self.jobs['items'][1]['spec']['suspend'] = False
        with self.assertRaises(policy_checks.Deferred):
            policy_checks.check_lock_activity(self.cd, ('pipeline',))

    def test_any_live_or_terminating_pod_keeps_the_job_busy(self):
        ref = dict(kind='Job', uid=self.job['metadata']['uid'], name='day-close-a')
        pod = dict(kind='Pod', metadata=dict(ownerReferences=[ref]), status={})
        self.guard['pods'] = listing(pod)
        for phase in ('Pending', 'Running', 'Unknown', None):
            pod['status']['phase'] = phase
            self.assertFalse(self.idle())
        pod['status']['phase'] = 'Succeeded'
        self.assertTrue(self.idle())
        pod['metadata']['deletionTimestamp'] = 'now'
        self.assertFalse(self.idle())

    def test_job_labels_and_unrelated_pods(self):
        pod = dict(kind='Pod', metadata=dict(labels={}), status=dict(phase='Running'))
        self.guard['pods'] = listing(pod)
        self.assertTrue(self.idle())
        for key, value in [('job-name', 'day-close-a'), ('controller-uid', 'day-close-a-uid')]:
            for prefix in ('', 'batch.kubernetes.io/'):
                with patch.dict(pod['metadata']['labels'], {prefix + key: value}):
                    self.assertFalse(self.idle())

    def test_incomplete_inventory_does_not_clear_a_hold(self):
        for items in (self.jobs, self.guard['pods'], self.guard['policies']):
            with patch.dict(items['metadata'], {'continue': 'more'}), self.assertRaises(ValueError):
                self.idle()
        self.guard['policies']['items'].remove(self.binding)
        self.assertFalse(self.idle())

    def test_stale_disabled_or_unbound_guards_cannot_allow_resume(self):
        for data, update in [
                (self.policy['status'], dict(observedGeneration=1)),
                (self.policy['status'], dict(typeChecking=None)),
                (self.policy['status'], dict(typeChecking=dict(expressionWarnings=[{}]))),
                (self.policy['spec'], dict(failurePolicy='Ignore')),
                (self.policy['spec'], dict(matchConditions=[])),
                (self.binding['metadata'], dict(deletionTimestamp='now')),
                (self.binding['spec'], dict(validationActions=['Audit'])),
                (self.binding['spec']['paramRef'], dict(name='other')),
                (self.binding['spec']['paramRef'], dict(parameterNotFoundAction='Allow'))]:
            with patch.dict(data, update):
                self.assertFalse(self.idle())

    @unittest.skipUnless(shutil.which('kubectl'), 'requires local kubectl kustomize')
    def test_kustomize_preserves_reviewed_job_policies(self):
        from job_guard import covered, POLICIES
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            shutil.copyfile(ARGO / 'release-lock.yaml', root / 'release-lock.yaml')
            (root / 'kustomization.yaml').write_text('resources: [release-lock.yaml]\n', encoding='utf8')
            rendered = subprocess.check_output(['kubectl', 'kustomize', directory])
        specs = {(d['kind'], d['metadata']['name']): d['spec'] for d in yaml.safe_load_all(rendered)
                 if d['kind'] != 'ConfigMap'}
        for obj in self.guard['policies']['items']:
            obj['spec'] = specs[obj['kind'], obj['metadata']['name']]
        self.assertTrue(covered(self.guard['policies'], set(POLICIES.values())))

    def test_policy_only_extends_job_scopes(self):
        for rule in (self.policy, self.redis):
            spec = rule['spec']
            match, = spec['matchConstraints']['resourceRules']
            self.assertEqual(match['operations'], ['CREATE', 'UPDATE'])
            self.assertEqual(match['resources'], ['jobs'])
            conditions = ' '.join(c['expression'] for c in spec['matchConditions'])
            self.assertIn('oldObject.spec.suspend', conditions)
            self.assertIn('!object.spec.suspend', conditions)
            self.assertIn('oldObject.metadata.?generateName', conditions)
            self.assertIn("oldObject.metadata.?labels[?'app']", conditions)
        airflow = list(yaml.safe_load_all((ARGO / 'release-lock.yaml').read_bytes()))[-2]
        self.assertEqual(airflow['spec']['matchConstraints']['resourceRules'][0]['operations'], ['CREATE'])

    def test_shared_job_requires_both_scopes(self):
        from job_guard import blocking
        info = listing(paused('redis-recovery-example', '--replay-run-id'))
        self.assertFalse(blocking(info, evidence=self.guard))
        self.redis_binding['spec']['validationActions'] = ['Warn']
        self.assertTrue(blocking(info, evidence=self.guard))
        self.assertFalse(blocking(info, 'pipeline', evidence=self.guard))

    def test_missing_proof_or_partial_pod_list_fails_closed(self):
        from job_guard import blocking
        self.assertTrue(blocking(self.jobs))
        self.guard['pods'] = {'items': []}
        with self.assertRaises(ValueError):
            blocking(self.jobs, evidence=self.guard)

    def test_recovery_readback_is_required_before_redis_activation(self):
        import os
        import redis_handover as handover
        from test_redis_handover import readback
        run = 'fixture'
        inputs = dict(run=handover.fingerprint(run), group='example', topic='example')
        snapshot = dict(inputs=inputs, members={handover.APP: dict(p1='a', p2='b', p3='c')})
        proof = readback(snapshot, handover)
        lock = dict(data=dict(owner='scoped-v1', **{s: proof['owner'] for s in handover.release_lock.SLOTS}))
        with patch.dict(os.environ, CD_STREAM_RUN_ID=run, CD_REDIS_LEGACY_SHA256=handover.code.LEGACY_DIGEST):
            with self.assertRaisesRegex(ValueError, 'suspend'):
                handover.preflight(snapshot, proof, self.jobs, lock)
            handover.preflight(snapshot, proof, self.jobs, lock, self.guard)
            self.binding['spec']['validationActions'] = ['Audit']
            with self.assertRaisesRegex(ValueError, 'suspend'):
                handover.preflight(snapshot, proof, self.jobs, lock, self.guard)

    def test_gitops_stream_rechecks_after_release(self):
        import os
        import gitops_main
        from test_stream_release import context

        case = context('spark')
        docs = listing(*(dict(metadata=dict(name=k), **v) for k, v in case['maps'].items()))

        def read(*args):
            return {'configmap': docs, 'deployment': case['live']}.get(args[0], self.read(*args))

        self.cd.get.side_effect = read
        self.cd.remote.return_value = yaml.safe_dump(case['desired'])
        args = (self.cd, case['app'], 'fixture', case['image'])
        with patch.dict(os.environ, CD_STREAM_RUN_ID=case['expected_run']), patch.object(
                policy_checks, 'stream_state', return_value=case['probe']):
            before = gitops_main.stream(*args)
            gitops_main.stream(*args, before)
            self.job['spec']['suspend'] = False
            with self.assertRaises(policy_checks.Deferred):
                gitops_main.stream(*args)
            with self.assertRaisesRegex(ValueError, 'active'):
                gitops_main.stream(*args, before)

class FinalCloseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ARGO.parents[4] / "mlops/deploy/day-close-286/boundary_runner.py"
        spec = importlib.util.spec_from_file_location("runner286", path)
        cls.runner = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", [str(ARGO.parents[1] / "day-close"), *sys.path]):
            spec.loader.exec_module(cls.runner)

    def setUp(self):
        self.start = "2026-01-02T00:00:00Z"
        self.end = "2026-01-03T00:00:00Z"
        self.day = dict(schema_version=1, replay_run_id="fixture", behavior_topic="events",
                        record_kind="day_boundary", boundary_id="a"*64, boundary_time_utc=self.start,
                        offset_semantics="next_offset_exclusive", behavior_end_offsets={"0": 2, "1": 1})
        self.final = dict(self.day, record_kind="final", boundary_time_utc=self.end,
                          configured_end_utc=self.end, input_end_reason="source_exhausted",
                          last_emitted_event_time_utc="2026-01-02T23:59:59Z",
                          behavior_end_offsets={"0": 3, "1": 1})

    def test_only_full_last_day(self):
        def selected(**changes):
            data = {self.end: json.dumps(dict(self.final, **changes)), self.start: json.dumps(self.day)}
            return [r["record_kind"] for _, r in self.runner.boundaries(data, "fixture", "events")]

        self.assertEqual(selected(), ["day_boundary", "final"])
        for change in (dict(input_end_reason="stop"), dict(last_emitted_event_time_utc=self.end),
                       dict(configured_end_utc=self.start), dict(behavior_end_offsets={"0": 3}),
                       dict(behavior_end_offsets={"0": 2, "1": 1}), dict(behavior_end_offsets={"0": 1, "1": 4})):
            with self.subTest(change=change):
                self.assertEqual(selected(**change), ["day_boundary"])
        with self.assertRaises(ValueError):
            selected(replay_run_id="other")

    def test_prior_attempt_and_incomplete_listing(self):
        r = self.runner
        prefix = r.ANNOTATION
        args = SimpleNamespace(namespace="default", run_id="fixture")
        manifest = {"metadata": {"labels": {prefix + "run": "fixture"}}}
        ann = {prefix + "utc-day": "2026-01-02", prefix + "run-id": "fixture", prefix + "boundary-id": "a"*64}
        active = {"metadata": {"annotations": ann}}
        failed = dict(active, status={"conditions": [{"type": "Failed", "status": "True"}]})
        conflict = {"metadata": {"annotations": {**ann, prefix + "boundary-id": "b"*64}}}

        def submitted(*jobs, **metadata):
            with patch.object(r, "kube", return_value=json.dumps(dict(items=jobs, metadata=metadata))):
                return r.final_submitted(args, manifest, "2026-01-02", self.final)

        self.assertTrue(submitted(active))
        self.assertFalse(submitted(failed))
        with self.assertRaises(ValueError):
            submitted(active, conflict)
        with self.assertRaises(ValueError):
            submitted(**{"continue": "next"})

    def test_release_checks_active_run_and_publisher_keys(self):
        args = SimpleNamespace(namespace="default", run_id="fixture", action_topic="events",
                               refined_topic="clean", online=True, online_redis_secret="redis", spark_publisher=True)
        data = dict(RUN_ID="fixture", ACTION_TOPIC="events", REFINED_TOPIC="clean", DATA06_REPLAY_SPEED="10")
        values = {"delta-state": "Bound", "airflow-training": "fixture", "team5-dockerhub": ".dockerconfigjson",
                  "redis": "REDIS_URL", "delta-rustfs-credentials": "rustfs-spark.jceks",
                  "fallback-publisher": "", "nov-full-20261212-run": json.dumps(dict(data=data)),
                  "redis-consumer-run": json.dumps(dict(data=data))}
        with patch.object(self.runner, "kube", side_effect=lambda *cmd: values[cmd[3]]):
            self.runner.launch_dependencies(args)
            for name in ("redis", "delta-state", "airflow-training", "delta-rustfs-credentials"):
                with patch.dict(values, {name: ""}), self.assertRaises(ValueError):
                    self.runner.launch_dependencies(args)
            args.spark_publisher = False
            with self.assertRaises(ValueError):
                self.runner.launch_dependencies(args)
            values["fallback-publisher"] = "AWS_ACCESS_KEY_ID\nAWS_SECRET_ACCESS_KEY"
            self.runner.launch_dependencies(args)
