"""Offline checks for the four independent transition reviews."""
import unittest

from test_release import SHA, release
import test_gitops_cutover
import test_mlflow_handover
import cutover_review as review


def evidence(name):
    role = review.ROLES[name]
    image = f'{release.images.REPO}:{role}-sha-{SHA[:7]}@sha256:' + 'c' * 64
    entry = dict(image=image, targets=[name])
    candidate = dict(schema=1, commit=SHA, gitops_revision='b'*40, images={role: entry})
    row = dict(review.success.receipt(SHA, image, role), build=79)
    ledger = dict(schema=1, phase='ci', services={name: row})
    return dict(app=name, main='b'*40, dev=SHA, build=79, candidate=candidate, ledger=ledger, pairs={})


class Review(unittest.TestCase):
    def test_only_exact_revisions(self):
        for name in ('redis-consumer', 'feedback-bronze-1216'):
            data = evidence(name)
            self.assertEqual(review.review(data)['review_only_delta'], {name: [SHA, 'b'*40]})
            for key in ('dev', 'main'):
                self.assertFalse(review.review(dict(data, **{key: 'f'*40}))['review_only_delta'])
            self.assertEqual(data['pairs'], {})

    def test_wrong_receipt(self):
        for field, value in [('digest', 'sha256:'+'d'*64), ('build', 78), ('commit', 'd'*40)]:
            data = evidence('redis-consumer')
            data['ledger']['services']['redis-consumer'][field] = value
            with self.assertRaises(ValueError):
                review.review(data)

    def test_cart_waits_for_db_and_drain(self):
        data = evidence('cart-worker')
        self.assertIn('wait-db-schema', review.review(data)['pending'])
        data['db_schema_verified'] = True
        self.assertIn('verify-drain-or-first-handover', review.review(data)['pending'])
        self.assertNotIn('review_only_delta', review.review(data))

    def test_no_schedule_overwrite(self):
        case = test_gitops_cutover.Cutover()
        case.rev = 'b'*40
        live, _, target = case.airflow_fixture()
        with self.assertRaisesRegex(ValueError, 'overwrite'):
            review.airflow_review(live, target, {'REPLAY_RUN_ID': 'new'})

    def test_mlflow_readback_still_required(self):
        target = test_mlflow_handover.fixture()
        live = test_mlflow_handover.inventory(target)
        data = dict(app='mlflow', main='b'*40, live=live, rendered=target)
        self.assertIn('verify-readback', review.review(data)['pending'])

    def test_unrelated_target(self):
        with self.assertRaises(ValueError):
            review.review(dict(main=SHA, app='unregistered'))
