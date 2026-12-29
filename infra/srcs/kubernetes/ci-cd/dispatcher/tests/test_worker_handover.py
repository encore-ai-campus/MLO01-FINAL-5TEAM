"""Synthetic worker image, first handover and activation checks. No service clients."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from test_release import DISPATCH, SHA, detect_changes, receipt, release
import gitops_cutover as cutover
import success

CART = 'cart-worker'
CONVERSION = 'conversion-request-worker'
MAIN = 'f' * 40
PREVIOUS = 'sha256:' + 'a' * 64


def fixture(app):
    container = release.WORKLOADS[app][0][1][0]
    old = release.images.REPO + (':web-v1' if app == CART else ':conversion-worker-258-13c31b88f54f')
    target = dict(name=container, image=old + '@' + PREVIOUS)
    spec = dict(containers=[target], terminationGracePeriodSeconds=90)
    dep = dict(kind='Deployment', metadata=dict(name=app, uid='dep', generation=2),
               status=dict(observedGeneration=2, readyReplicas=1, availableReplicas=1, updatedReplicas=1),
               spec=dict(replicas=1, strategy=dict(type='Recreate'), template=dict(spec=spec)))
    desired = [deepcopy(dep)]
    spec['terminationGracePeriodSeconds'] = 30
    if app == CART:
        target['image'] = old
    rs = dict(kind='ReplicaSet', metadata=dict(uid='rs', ownerReferences=[
        dict(controller=True, kind='Deployment', uid='dep')]))
    pod = dict(kind='Pod', metadata=dict(name='instance', uid='pod', ownerReferences=[
        dict(controller=True, kind='ReplicaSet', uid='rs')]), status=dict(
            phase='Running', conditions=[dict(type='Ready', status='True')],
            containerStatuses=[dict(name=container, ready=True, containerID='runtime', imageID=PREVIOUS)]))
    return dict(kind='List', items=[dep, rs, pod]), desired


class FirstWorker(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.candidate = dict(receipt('frontend', 'conversion-worker'), gitops_revision=MAIN)
        self.candidate['checks'] = ['frontend', 'conversion-worker']
        self.state = success.update(self.root, 'ci', 101, success.published(self.candidate))
        self.args = Mock(head=SHA, revision=MAIN, build=101, success=self.root / 'success.json')

    def review(self, app, *data):
        import worker_review
        self.args.app = app
        self.args.candidate.read_bytes.return_value = json.dumps(self.candidate).encode()
        return worker_review.review(self.args, *(data or fixture(app)))

    def test_changed_worker_check_builds_only_both_images(self):
        plan = detect_changes.plan(['infra/srcs/kubernetes/ci-cd/dispatcher/worker-image.sh'],
                                   detect_changes.load_rules())
        self.assertFalse(plan['review_required'])
        self.assertEqual(plan['ci']['builds'], {'frontend': 'web', 'conversion-worker': 'conversion-worker'})
        self.assertEqual(plan['cd_candidates']['images']['web'], ['frontend', CART])

    def test_preview_never_adds_frontend_or_edits_input(self):
        for app, role in ((CART, 'web'), (CONVERSION, 'conversion-worker')):
            live, rendered = fixture(app)
            saved = deepcopy((live, rendered))
            result = self.review(app, live, rendered)
            self.assertEqual(saved, (live, rendered))
            self.assertEqual(result['app'], app)
            self.assertEqual(result['previous'].split('@')[1], PREVIOUS)
            self.assertEqual(result['candidate'], self.candidate['images'][role]['image'])
            self.assertEqual(result['mode'], 'review-only')

    def test_reject_changed_receipts_and_shared_target_removal(self):
        for key, value in (('head', MAIN), ('revision', SHA), ('build', 102)):
            with self.subTest(key=key), patch.object(self.args, key, value), self.assertRaises(ValueError):
                self.review(CART)
        self.candidate['images']['web']['targets'].remove('frontend')
        with self.assertRaises(ValueError):
            self.review(CART)

    def test_reject_changed_digest(self):
        image = self.candidate['images']['conversion-worker']
        image['image'] = image['image'][:-64] + 'c' * 64
        with self.assertRaises(ValueError):
            self.review(CONVERSION)

    def test_block_moving_or_unknown_baseline(self):
        for issue in ('running-image', 'terminating', 'environment', 'strategy', 'grace', 'affinity'):
            live, desired = fixture(CONVERSION)
            pod = live['items'][-1]
            spec = live['items'][0]['spec']
            if issue == 'running-image':
                pod['status']['containerStatuses'][0]['imageID'] = 'sha256:' + 'b'*64
            elif issue == 'terminating':
                live['items'].append(dict(kind='Pod', metadata=dict(uid='old', deletionTimestamp='now')))
            elif issue == 'environment':
                spec['template']['spec']['containers'][0]['env'] = [{'name': 'X'}]
            elif issue == 'strategy':
                spec['strategy']['type'] = 'RollingUpdate'
            elif issue == 'grace':
                desired[0]['spec']['template']['spec']['terminationGracePeriodSeconds'] = 30
            else:
                spec['template']['spec']['affinity'] = {'nodeAffinity': {}}
            with self.subTest(issue=issue), self.assertRaises(ValueError):
                self.review(CONVERSION, live, desired)

    def test_activation_requires_matching_new_pod_evidence(self):
        for app, role in ((CART, 'web'), (CONVERSION, 'conversion-worker')):
            live, desired = fixture(app)
            ref = self.candidate['images'][role]['image']
            desired[0]['spec']['template']['spec']['containers'][0]['image'] = ref
            live['items'][0] = deepcopy(desired[0])
            live['items'][-1]['status']['containerStatuses'][0]['imageID'] = ref
            proof = dict(app=app, revision=MAIN, pod=dict(name='instance', uid='pod', container='runtime'),
                         activity=dict(drain_supported=True, metrics_valid=True, redis_ok=True))
            cutover.worker_ready(app, live, desired, MAIN, proof)
            for changed in (dict(app='other'), dict(revision=SHA), dict(pod={}), dict(activity={})):
                with self.subTest(app=app, changed=changed), self.assertRaises(ValueError):
                    cutover.worker_ready(app, live, desired, MAIN, dict(proof, **changed))

    def test_initial_tags_cannot_enable_automatic_sync(self):
        for app in (CART, CONVERSION):
            live, desired = fixture(app)
            live['items'][0] = deepcopy(desired[0])
            with self.subTest(app=app), self.assertRaisesRegex(ValueError, 'pinned worker image'):
                cutover.worker_ready(app, live, desired, MAIN, {})

    def test_pending_publication_cannot_seed_a_first_replacement(self):
        self.state['unpublished'] = {CART: dict(role='web', commit=SHA, build=102)}
        self.args.success.write_text(json.dumps(self.state), encoding='utf8')
        with self.assertRaisesRegex(ValueError, 'publication receipt'):
            self.review(CART)

    def test_compare_blocks_old_grace_and_enable_without_proof(self):
        live, desired = fixture(CONVERSION)
        self.assertIn(CONVERSION + '.terminationGracePeriodSeconds', cutover.compare(CONVERSION, live, desired))
        live['items'][0] = deepcopy(desired[0])
        args = Mock(action='enable', app=CONVERSION, worker_evidence=None, check_refs=False)
        args.live.read_bytes.return_value = json.dumps(live).encode()
        args.rendered.read_bytes.return_value = json.dumps(desired[0]).encode()
        with self.assertRaisesRegex(ValueError, 'worker-evidence'):
            cutover.require_match(args, None)


class ImageComparison(unittest.TestCase):
    def test_bundled_file_is_checked_offline_by_id(self):
        shell = str(Path(os.environ['ProgramFiles']) / 'Git/bin/bash.exe') if os.name == 'nt' else 'sh'
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        script = DISPATCH / 'worker-image.sh'
        self.assertIn('worker-image.sh', (DISPATCH/'smoke.sh').read_text(encoding='utf8'))
        fake = folder / 'docker'
        fake.write_text("""#!/bin/sh
set -eu
test "$*" != ""
case "$*" in
    'run --rm -i --pull never --network none --entrypoint python3 sha256:fixture -B -c '*) ;;
    *) exit 9 ;;
esac
shift 11
test "$1" = -c
test "$3" = "$EXPECTED"
"$PY_TEST" -B -c "$2" image
""", encoding='utf8', newline='\n')
        fake.chmod(0o755)
        for name, src, dest in [
            ('frontend', 'web/store/management/commands/run_cart_worker.py', '/app/store/management/commands/run_cart_worker.py'),
            ('conversion-worker', 'web/recommendation_api/conversion_request_worker.py', '/app/conversion_request_worker.py'),
        ]:
            (folder/src).parent.mkdir(parents=True, exist_ok=True)
            (folder/src).write_bytes(b'checked\r\n')
            for body, ok in ((b'checked\n', True), (b'old\n', False), (b'', False)):
                (folder/'image').write_bytes(body)
                result = subprocess.run([shell, '-c', 'docker() { "$PWD/docker" "$@"; }; file="$1"; set -- "$2" sha256:fixture; . "$file"',
                                         'test', script.as_posix(), name], cwd=folder, capture_output=True,
                                        env=dict(os.environ, EXPECTED=dest, PY_TEST=Path(sys.executable).as_posix(), MSYS2_ARG_CONV_EXCL='*'))
                self.assertEqual(result.returncode == 0, ok, result.stderr)
