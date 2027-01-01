"""Exercise the real dispatcher candidate and CD plan with local files only."""
import json
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

import yaml

from test_release import receipt, release, SHA, DISPATCH
import success as ledger


def evidence(plan):
    events = [dict(event='candidate', revision=plan['commit'])]
    for app, item in plan['applications'].items():
        if item['action'] not in ('guarded', 'sync'):
            continue
        state = {}
        for target, ref in item['images'].items():
            if target == 'airflow-worker-release':
                state['training'] = dict(worker=ref, commit=plan['commit'])
            elif app in release.TEMPLATES:
                state['template'] = ref
            else:
                for name, containers in release.WORKLOADS.get(app, [(app, ['copy-static', 'django'] if app == 'frontend' else ['main'])]):
                    state[name] = dict.fromkeys(containers, ref)
        events.append(dict(app=app, event='verified', state=state))
    return events


class Success(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.ci = self.root / 'ci'
        self.cd = self.root / 'cd'
        self.ci.mkdir()
        self.cd.mkdir()
        self.candidate = receipt('frontend')
        self.plan = release.build_plan(self.candidate, feedback=False)
        self.events = evidence(self.plan)

    def test_separate_revisions_and_retained_services(self):
        old = ledger.published(self.candidate)
        ledger.update(self.ci, 'ci', 12, old)
        deployed = ledger.deployed(self.candidate, self.plan, self.events)
        ledger.update(self.cd, 'cd', 2, deployed)
        newer = ledger.published(receipt('frontend', sha='f'*40))
        ledger.update(self.ci, 'ci', 13, newer)
        ledger.update(self.ci, 'ci', 14, ledger.published(receipt('backend')))
        ci = ledger.read(self.ci / 'success.json', 'ci')['services']
        cd = ledger.read(self.cd / 'success.json', 'cd')['services']
        self.assertEqual(ci['frontend']['commit'], 'f'*40)
        self.assertEqual(cd['cart-worker']['commit'], SHA)
        self.assertNotIn('backend', cd)
        self.assertEqual(ci['backend']['digest'], ci['backend']['image'].split('@')[1])
        self.assertEqual(ci['frontend']['build'], 13)

    def test_all_roles_and_profiles(self):
        candidate = receipt(feedback=True)
        ci = ledger.published(candidate)
        for profile in ('spark', 'spark-nov-full', 'operator'):
            plan = release.build_plan(candidate, feedback=True, streams=True, profile=profile)
            cd = ledger.deployed(candidate, plan, evidence(plan))
            self.assertEqual(cd, {name: row for name, row in ci.items()
                                 if name not in ('spark', 'spark-nov-full', 'delta')
                                 or name == profile or name == 'delta' and profile != 'operator'})
            self.assertNotEqual(cd['airflow']['digest'], cd['airflow-worker-release']['digest'])

    def test_training_only_does_not_advance_controller(self):
        candidate = receipt('ml')
        plan = release.build_plan(candidate, feedback=False)
        self.assertEqual(set(ledger.deployed(candidate, plan, evidence(plan))), {'airflow-worker-release'})

    def test_held_and_suspended_not_deployed(self):
        candidate = receipt('spark')
        for profile in ('spark', 'operator'):
            plan = release.build_plan(candidate, feedback=False, streams=profile == 'operator', profile=profile)
            self.assertEqual(ledger.deployed(candidate, plan, [dict(event='verified-suspended')]), {})

    def test_manifest_only_uses_actual_digest(self):
        candidate = dict(self.candidate, images={}, manifests=['frontend'])
        plan = release.build_plan(candidate, feedback=False)
        image = ledger.published(receipt('frontend', sha='b'*40))['frontend']['image']
        state = dict(frontend=dict(django=image, **{'copy-static': image},
                                   nginx='nginx@sha256:' + 'e'*64, envoy='envoy@sha256:' + 'f'*64))
        events = [self.events[0], dict(event='verified', app='frontend', state=state)]
        result = ledger.deployed(candidate, plan, events)['frontend']
        self.assertEqual(result, ledger.receipt(SHA, image))

    def test_manifest_only_pinned_legacy_tag(self):
        candidate = dict(self.candidate, images={}, manifests=['cart-worker'])
        plan = release.build_plan(candidate, feedback=False)
        image = 'seonghyeonjo2/final-project:web-v1@sha256:' + '3'*64
        events = [self.events[0], dict(event='verified', app='cart-worker',
                                      state={'cart-worker': {'cart-worker': image}})]
        result = ledger.deployed(candidate, plan, events)
        self.assertEqual(result['cart-worker']['digest'], 'sha256:' + '3'*64)
        with self.assertRaises(ValueError):
            ledger.receipt(SHA, image, 'web')
        with self.assertRaises(ValueError):
            ledger.receipt(SHA, image.split('@')[0])

    def test_incomplete_or_rolled_back_never_promoted(self):
        for events in ([], self.events[:-1], self.events + [self.events[-1]],
                       *[self.events + [dict(event=x)] for x in ('failed', 'restored', 'manual-recovery', 'lock-retained')]):
            with self.assertRaises(ValueError):
                ledger.deployed(self.candidate, self.plan, events)

    def test_wrong_digest_or_commit(self):
        self.events[1]['state']['frontend']['django'] += '0'
        with self.assertRaises(ValueError):
            ledger.deployed(self.candidate, self.plan, self.events)
        self.candidate['commit'] = 'b'*40
        with self.assertRaises(ValueError):
            ledger.published(self.candidate)

    def test_write_failure_and_stale_build(self):
        rows = ledger.published(self.candidate)
        ledger.update(self.ci, 'ci', 3, rows)
        path = self.ci / 'success.json'
        original = path.read_bytes()
        with patch.object(ledger.os, 'replace', side_effect=OSError), self.assertRaises(OSError):
            ledger.update(self.ci, 'ci', 4, rows)
        with self.assertRaises(ValueError):
            ledger.update(self.ci, 'ci', 2, rows)
        with self.assertRaises(ValueError):
            ledger.update(self.ci, 'cd', 5, rows)
        self.assertEqual(original, path.read_bytes())
        path.write_text('{')
        with self.assertRaises(ValueError):
            ledger.update(self.ci, 'ci', 5, rows)
        self.assertEqual(path.read_text(), '{')

    def test_dag_survives_image_only_build(self):
        hashes = {name: 'a'*64 for name in ledger.dag_bundle.NAMES}
        record = dict(commit=SHA, hashes=hashes)
        ledger.update(self.ci, 'ci', 4, {}, record)
        with self.assertRaisesRegex(ValueError, 'Stale'):
            ledger.update(self.ci, 'ci', 4, ledger.published(self.candidate))
        ledger.update(self.ci, 'ci', 5, ledger.published(self.candidate))
        result = ledger.undeployed(self.ci, self.cd, SHA, set())
        self.assertEqual(result['manifests'], ['airflow'])
        self.assertIn('web', result['images'])
        self.assertEqual(ledger.read(self.ci/'success.json', 'ci')['dags']['build'], 4)
        other = dict(record, hashes={name: 'c'*64 for name in hashes})
        ledger.update(self.cd, 'cd', 1, {}, other)
        self.assertFalse(ledger.undeployed(self.ci, self.cd, SHA, set())['manifests'])
        with self.assertRaisesRegex(ValueError, 'Invalid Airflow'):
            ledger.update(self.ci, 'ci', 6, {}, dict(record, hashes={'unknown.py': '0'*64}))

    def test_dag_release_evidence(self):
        hashes = ledger.dag_bundle.hashes(release.K8S / 'airflow/dags')
        candidate = dict(commit=SHA, gitops_revision='a'*40, dags=hashes,
                         checks=['airflow'], manifests=['airflow'])
        item = dict(action='sync', dags=hashes)
        plan = dict(commit=SHA, gitops_revision='a'*40, applications={'airflow': item})
        projection = dict(event='dag-projection', app='airflow', hashes=hashes)
        verified = dict(event='verified', app='airflow')
        done = dict(event='release-complete')
        for events in ([verified, done], [verified, projection, done], [projection, verified],
                       [dict(projection, hashes={}), verified, done]):
            with self.assertRaisesRegex(ValueError, 'projection'):
                ledger.dag_receipt(candidate, plan, events)
        item['action'] = 'hold'
        self.assertIsNone(ledger.dag_receipt(candidate, plan, []))
        with self.assertRaisesRegex(ValueError, 'Unverified'):
            ledger.dag_receipt(dict(candidate, checks=[]))

    def test_compare_ledgers(self):
        from test_release import ci
        import detect_changes
        self.assertFalse(ledger.undeployed(self.ci, self.cd, SHA, set())['images'])
        old = ledger.published(receipt('frontend', sha='c'*40))
        ledger.update(self.ci, 'ci', 1, old)
        api = ledger.published(receipt('backend'))
        ledger.update(self.ci, 'ci', 2, api)
        ledger.update(self.cd, 'cd', 1, api)
        # A was published while CD was off. B was deployed. Only A needs current dev validation.
        carry = ledger.undeployed(self.ci, self.cd, SHA, set())
        self.assertEqual(carry['images'], {'web': ['cart-worker', 'frontend']})
        self.assertEqual(carry['published'], {})
        rules = detect_changes.load_rules()
        for changed in ([], ['web/recommendation_api/main.py'], ['infra/srcs/kubernetes/backend/deployment.yaml']):
            plan = detect_changes.plan(changed, rules, carry=carry)
            self.assertIn('frontend', plan['ci']['checks'])
            self.assertIn('web', plan['cd_candidates']['images'])
            if changed and changed[0].startswith('web/'):
                self.assertIn('api', plan['cd_candidates']['images'])
        # A later CD restoration takes priority, even for a different digest.
        restored = dict(old['frontend'], digest='sha256:'+'f'*64,
                        image=old['frontend']['image'].split('@')[0]+'@sha256:'+'f'*64)
        ledger.update(self.cd, 'cd', 2, {'frontend': restored})
        self.assertEqual(ledger.undeployed(self.ci, self.cd, SHA, set())['images'], {'web': ['cart-worker']})
        ledger.update(self.ci, 'ci', 3, ledger.published(receipt('frontend')))
        carry = ledger.undeployed(self.ci, self.cd, SHA, set())
        self.assertEqual(set(carry['published']), {'web'})
        self.assertEqual(ci.reuse_receipts(dict(head=SHA, tags={'frontend': carry['published']['web'].split('@')[0]},
                                                ci={'builds': {'frontend': 'web'}}), carry),
                         {'frontend': carry['published']['web']})

    def test_compare_held_and_invalid_records(self):
        rows = ledger.published(receipt('spark', feedback=True))
        ledger.update(self.ci, 'ci', 1, rows)
        self.assertFalse(ledger.undeployed(self.ci, self.cd, SHA, set(rows))['images'])
        self.assertEqual(ledger.undeployed(self.ci, self.cd, SHA, {'spark'})['images'],
                         {'spark-stream': ['delta', 'feedback-bronze-1216']})
        with self.assertRaises(ValueError):
            ledger.undeployed(self.cd, self.ci, SHA, set())
        (self.ci / 'success.json').write_text('{', encoding='ascii')
        with self.assertRaises(ValueError):
            ledger.undeployed(self.ci, self.cd, SHA, set())

    def test_ci_preflight_uses_mounted_ci_ledger_without_writing_success(self):
        with patch.object(sys, 'argv', ['success.py', 'ci-preflight']), \
                patch.dict(ledger.os.environ, {'BUILD_NUMBER': '8'}), \
                patch.object(ledger, 'require_mount') as mount, \
                patch.object(ledger, 'ROOT', self.ci), patch.object(ledger, 'OUT', self.ci), \
                patch.object(ledger, 'update', wraps=ledger.update) as update:
            ledger.main()
        mount.assert_called_once_with()
        update.assert_called_once_with(self.ci, 'ci', 8, {})
        self.assertFalse((self.ci / 'success.json').exists())
        self.assertFalse((self.ci / 'deployment.jsonl').exists())

    def test_deferred_work_never_advances_success_or_clears_other_targets(self):
        old = ledger.update(self.ci, 'ci', 1, ledger.published(self.candidate))
        path = self.ci / 'success.json'
        deferred = {'frontend': dict(role='web', commit='f'*40), 'backend': dict(role='api', commit='f'*40)}
        queued = ledger.update(self.ci, 'ci', 2, {}, deferred=deferred)
        self.assertEqual(old['services'], queued['services'])
        with self.assertRaisesRegex(ValueError, 'Stale'):
            ledger.update(self.ci, 'ci', 2, {})
        with self.assertRaisesRegex(ValueError, 'CI publication queue'):
            ledger.update(self.cd, 'cd', 1, {}, deferred=deferred)
        with self.assertRaisesRegex(ValueError, 'Invalid unpublished'):
            ledger.update(self.ci, 'ci', 3, {}, deferred={'frontend': dict(role='web', commit='short')})
        api = ledger.published(receipt('backend', sha='e'*40))
        with self.assertRaisesRegex(ValueError, 'Wrong image role'):
            ledger.update(self.ci, 'ci', 3, {'frontend': api['backend']})
        with patch.object(ledger.os, 'replace', side_effect=OSError('disk full')), self.assertRaises(OSError):
            ledger.update(self.ci, 'ci', 3, api)
        self.assertEqual(ledger.read(path, 'ci'), queued)
        self.assertEqual(ledger.update(self.ci, 'ci', 3, {}), queued)
        updated = ledger.update(self.ci, 'ci', 3, api)
        self.assertEqual(set(updated['unpublished']), {'frontend'})
        self.assertEqual(updated['services']['frontend'], old['services']['frontend'])
        self.assertFalse((self.cd / 'success.json').exists())

    def test_publication_ledger_is_read_only_during_planning(self):
        pod = yaml.safe_load((DISPATCH / 'plan-ledger-agent.yaml').read_bytes())['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual(pod['volumes'], [dict(name='success', persistentVolumeClaim=dict(
            claimName='team5-ci-success', readOnly=True))])
        mounts = {c['name']: c.get('volumeMounts', []) for c in pod['containers']}
        self.assertEqual(mounts, dict(jnlp=[], python=[dict(name='success', mountPath=ledger.ROOT.as_posix(),
                                                            readOnly=True)]))
        self.assertNotIn('volumes', yaml.safe_load((DISPATCH / 'plan-agent.yaml').read_bytes())['spec'])
        job = (DISPATCH / 'Jenkinsfile').read_text(encoding='utf8')
        self.assertIn("CI_RESUME_PUBLICATION = trusted && env.CI_PUBLISH_ENABLED == 'true'", job)
        self.assertIn('if [ "$CI_RESUME_PUBLICATION" = true ]; then set -- "$@" --resume-unpublished', job)
        self.assertIn("if (publish || (trusted && mode == 'normal' && builds))", job)
        self.assertLess(job.index('!verified.keySet().containsAll(expected)'), job.index('success.py ci-defer'))
        self.assertLess(job.index('if (!publish)'), job.index('success.py ci-defer'))
        self.assertLess(job.index('return', job.index('success.py ci-defer')), job.index('ci.py collect'))

    def test_agent_and_job_boundaries(self):
        volumes = list(yaml.safe_load_all((DISPATCH / 'success-volumes.yaml').read_bytes()))
        claims = {v['metadata']['name'] for v in volumes if v['kind'] == 'PersistentVolumeClaim'}
        self.assertEqual(claims, {'team5-ci-success', 'team5-cd-success'})
        self.assertEqual(len({v['spec']['local']['path'] for v in volumes if v['kind'] == 'PersistentVolume'}), 2)
        pod = yaml.safe_load((DISPATCH / 'cd-agent.yaml').read_bytes())['spec']
        self.assertFalse(pod['automountServiceAccountToken'])
        self.assertEqual(pod['volumes'][1]['persistentVolumeClaim'],
                         {'claimName': 'team5-ci-success', 'readOnly': True})
        self.assertIn(dict(name='published', mountPath='/var/lib/team5-published', readOnly=True),
                      next(c for c in pod['containers'] if c['name'] == 'python')['volumeMounts'])
        self.assertEqual(pod['volumes'][0]['persistentVolumeClaim']['claimName'], 'team5-cd-success')

        for template, claim in [('ci-success-agent.yaml', 'team5-ci-success'),
                                ('cd-agent.yaml', 'team5-cd-success')]:
            pod = yaml.safe_load((DISPATCH / template).read_bytes())['spec']
            self.assertFalse(pod['automountServiceAccountToken'])
            volumes = {v['name']: v['persistentVolumeClaim']['claimName'] for v in pod['volumes']}
            python, = [c for c in pod['containers'] if c['name'] == 'python']
            mount, = [m for m in python['volumeMounts'] if m['mountPath'] == str(ledger.ROOT.as_posix())]
            self.assertEqual(volumes[mount['name']], claim)
            jnlp, = [c for c in pod['containers'] if c['name'] == 'jnlp']
            self.assertNotIn('volumeMounts', jnlp)
        ci = (DISPATCH / 'Jenkinsfile').read_text(encoding='utf8')
        cd = (DISPATCH.parent / 'argocd/Jenkinsfile').read_text(encoding='utf8')
        self.assertEqual(ci.count("yaml: pods['dispatcher/ci-success-agent']"), 2)
        self.assertLess(ci.index('success.py ci-preflight'), ci.index('publish.sh'))
        self.assertLess(ci.index('operator_ci.py collect'), ci.index("success.py ci'"))
        self.assertLess(ci.index("success.py ci'"), ci.index("build job: 'team5-cd'"))
        self.assertLess(cd.index('success.py preflight'), cd.index('rollout.py'))
        self.assertLess(cd.index('rollout.py'), cd.index('success.py cd'))
