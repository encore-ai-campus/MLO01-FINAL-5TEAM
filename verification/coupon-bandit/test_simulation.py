"""모의 사용자와 정책 시험. 저장소 루트에서 python -m unittest discover -s verification/coupon-bandit"""
import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import simulation as sim

BASIC = sim.SCENARIOS["기준 가정"]


def make_users(assumption, size=60_000, seed=0):
    rng = np.random.default_rng(seed)
    probability = rng.choice([0.05, 0.10, 0.299, 0.30, 0.6], size)
    return sim.Users(probability, np.full(size, 100.0), assumption, np.random.default_rng([1, seed]))


class UsersTest(unittest.TestCase):
    def test_coupon_band_includes_ten_and_excludes_thirty_percent(self):
        self.assertEqual(sim.groups_of(np.array([0.099, 0.10, 0.299, 0.30])).tolist(), [0, 1, 1, 2])

    def test_same_user_with_same_coupon_has_same_result_in_every_policy(self):
        users = make_users(BASIC)
        outcomes = {}
        for name, policy in sim.POLICIES.items():
            action = policy(users, np.random.default_rng(7))
            for user, coupon, bought in zip(range(3000), action, users.outcome(action)[0]):
                self.assertEqual(outcomes.setdefault((user, coupon), bought), bought, name)

    def test_changing_the_exploration_seed_does_not_change_the_users(self):
        users, again = make_users(BASIC), make_users(BASIC)
        sim.bandit(users, np.random.default_rng(1))
        sim.bandit(again, np.random.default_rng(2))
        self.assertTrue((users.bought == again.bought).all())

    def test_net_revenue_is_price_minus_discount_only_when_bought(self):
        users = sim.Users(np.array([1.0, 0.0]), np.array([200.0, 200.0]), (sim.BASE * 0, sim.EDGES), np.random.default_rng(0))
        self.assertEqual(users.net.round(6).tolist(), [[200, 190, 180], [0, 0, 0]])

    def test_zero_effect_gives_the_same_purchases_for_every_coupon(self):
        users = make_users(sim.SCENARIOS["쿠폰 효과 0"])
        self.assertTrue((users.bought == users.bought[:, :1]).all())


class PolicyTest(unittest.TestCase):
    def test_current_rule_gives_ten_percent_only_in_the_coupon_band(self):
        users = make_users(BASIC)
        self.assertTrue(((sim.current_rule(users, None) == 2) == (users.group == 1)).all())

    def test_bandit_finds_the_group_that_responds(self):
        for responding in range(2):
            with self.subTest(group=responding):
                lift = np.zeros((3, 3))
                lift[responding] = [0, 0.05, 0.30]
                users = make_users((lift, sim.EDGES))
                late = sim.bandit(users, np.random.default_rng(3))[-10_000:]
                group = users.group[-10_000:]
                self.assertGreater((late[group == responding] == 2).mean(), 0.95)
                self.assertGreater((late[group == 2] == 0).mean(), 0.8)

    def test_bandit_finds_a_range_different_from_the_current_rule(self):
        rng = np.random.default_rng(5)
        probability = rng.uniform(0.05, 0.40, 100_000)
        lift = np.array([[0, 0, 0], [0, 0.05, 0.30], [0, 0, 0]])
        users = sim.Users(probability, np.full(100_000, 100.0), (lift, (0.06, 0.14)), rng)
        late, fine = sim.bandit_finding_range(users, np.random.default_rng(6))[-20_000:], users.fine[-20_000:]
        picked = [np.bincount(late[fine == b], minlength=3).argmax() for b in range(1, 12)]
        self.assertEqual(picked, [0, 2, 2, 2, 2, 2, 0, 0, 0, 0, 0])

    def test_purchase_bandits_learn_only_from_the_chosen_coupon(self):
        for policy in (sim.bandit_by_purchase, sim.bandit_finding_range):
            with self.subTest(policy=policy.__name__):
                users = make_users(BASIC)
                action = policy(users, np.random.default_rng(4))
                chosen = np.arange(3) == action[:, None]
                users.bought = np.where(chosen, users.bought, ~users.bought)
                self.assertTrue((policy(users, np.random.default_rng(4)) == action).all())

    def test_best_known_is_not_worse_than_any_policy_in_expectation(self):
        users = make_users(BASIC)
        expected = users.chance * (1 - sim.DISCOUNTS)
        rows = np.arange(len(expected))
        best = expected[rows, sim.best_known(users, None)].sum()
        for name, policy in sim.POLICIES.items():
            self.assertGreaterEqual(best, expected[rows, policy(users, np.random.default_rng(1))].sum(), name)

    def test_bandit_learns_only_from_the_chosen_coupon(self):
        users = make_users(BASIC)
        action = sim.bandit(users, np.random.default_rng(4))
        hidden = np.ones_like(users.net, dtype=bool)
        hidden[np.arange(len(action)), action] = False
        users.net[hidden] = 1e9
        self.assertTrue((sim.bandit(users, np.random.default_rng(4)) == action).all())


if __name__ == "__main__":
    unittest.main()
