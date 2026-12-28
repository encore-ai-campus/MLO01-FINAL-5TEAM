"""Local Thompson sampling checks. These observations are not service metrics."""
import random
import unittest
from unittest.mock import Mock, call

from ml.rec_model.exploration import home_exploration_item


class HomeExplorationTests(unittest.TestCase):
    def test_only_eligible_ids_compete_at_each_position(self):
        # Synthetic ranking after purchase and price exclusions. A high click
        # count cannot reintroduce a filtered item or move a fixed item.
        ids = [21, 18, 4, 10, 16, 20, 17, 2, 9, 6, 11]
        for slot, incumbent in enumerate(ids[:10], 1):
            counts = {incumbent: (4, 0), 11: (1, 1), 99: (100, 100)}
            for draws, expected in [([.8, .2], incumbent), ([.2, .8], 11)]:
                with self.subTest(slot=slot, expected=expected):
                    sampler = Mock()
                    sampler.betavariate.side_effect = draws
                    winner = home_exploration_item(ids, counts, slot=slot, rng=sampler)
                    self.assertEqual(winner, expected)
                    self.assertEqual(sampler.betavariate.call_args_list, [call(1, 5), call(2, 1)])

    def test_updated_feedback_changes_only_the_corresponding_beta_parameters(self):
        ids = list(range(1, 12))
        sampler = Mock()
        sampler.betavariate.side_effect = [.3, .8, .8, .3]
        for clicked in (0, 1):
            home_exploration_item(ids, {10: (5, 2), 11: (1, clicked)}, slot=10, rng=sampler)
        self.assertEqual(sampler.betavariate.call_args_list,
                         [call(3, 4), call(1, 2), call(3, 4), call(2, 1)])

    def test_empty_lookup_draws_once_for_each_eligible_product(self):
        ids = [str(i) for i in range(1, 13)]
        for draws, expected in [([.9, .2, .1], "10"), ([.1, .2, .9], "12")]:
            with self.subTest(expected=expected):
                sampler = Mock()
                sampler.betavariate.side_effect = draws
                self.assertEqual(home_exploration_item(ids, {}, slot=10, rng=sampler), expected)
                self.assertEqual(sampler.betavariate.call_args_list, [call(1, 1)] * 3)

    def test_no_observations_for_competing_items_use_uniform_prior(self):
        ids = list(range(1, 12))
        for counts in ({3: (40, 5)}, {1: (0, 0), 11: (0, 0), 99: (2, 2)}):
            with self.subTest(counts=counts):
                sampler = Mock()
                sampler.betavariate.side_effect = [.1, .9]
                self.assertEqual(home_exploration_item(ids, counts, slot=1, rng=sampler), 11)
                self.assertEqual(sampler.betavariate.call_args_list, [call(1, 1)] * 2)

    def test_failed_lookup_or_insufficient_candidates_skip_sampling(self):
        sampler = Mock()
        ids = list(range(1, 12))
        self.assertIsNone(home_exploration_item(ids, None, slot=10, rng=sampler))
        self.assertIsNone(home_exploration_item(ids[:10], {}, slot=10, rng=sampler))
        sampler.betavariate.assert_not_called()

    def test_no_draw_with_duplicate_candidates_or_corrupt_history(self):
        ids = list(range(1, 12))
        sampler = Mock()
        for ranking, counts in (
            (ids + [11], {10: (1, 0)}),
            (ids[:10] + [1], {10: (1, 0)}),
            (ids, {10: (1, 0), 11: (3, -1)}),
            (ids, {10: (1, 0), 11: (2.0, 1)}),
            (ids, {10: (1, 0), 11: (2,)}),
        ):
            with self.subTest(ranking=ranking, counts=counts):
                self.assertIsNone(home_exploration_item(ranking, counts, slot=10, rng=sampler))
        sampler.betavariate.assert_not_called()

    def test_unseen_item_can_win_with_uniform_prior(self):
        ids = list(range(1, 13))
        sampler = Mock()
        sampler.betavariate.side_effect = [.3, .9, .1]
        winner = home_exploration_item(ids, {7: (100, 30), 12: (4, 2)}, slot=7, rng=sampler)
        self.assertEqual(winner, 11)
        self.assertEqual(sampler.betavariate.call_args_list, [call(31, 71), call(1, 1), call(3, 3)])
        self.assertEqual(ids, list(range(1, 13)))
        display = ids[:10]
        display[6] = winner
        self.assertEqual(len(set(display)), 10)
        self.assertEqual(sum(a != b for a, b in zip(display, ids)), 1)

    def test_insufficient_candidates_missing_or_invalid_counts_keep_original(self):
        ids = list(range(1, 12))
        for size in (0, 1, 9, 10):
            self.assertIsNone(home_exploration_item(ids[:size], {1: (20, 2)}, slot=1))
        for counts in ([], {1: (2, 3)}, {1: (-1, 0)},
                       {1: (1, True)}, {1: (3, 0), 11: None}):
            self.assertIsNone(home_exploration_item(ids, counts, slot=1))
        for slot in (0, 11, True):
            self.assertIsNone(home_exploration_item(ids, {1: (20, 2)}, slot=slot))
        self.assertIsNone(home_exploration_item(ids + ['1'], {1: (20, 2)}, slot=1))

    def test_mixed_keys_cannot_reset_the_click_history_or_change_the_order(self):
        ids = list(range(1, 12))
        sampler = Mock()
        for counts in ({1: (4, 1), "11": (30, 0)}, {True: (4, 2)}, {1.0: (1, 0)}):
            self.assertIsNone(home_exploration_item(ids, counts, slot=1, rng=sampler))
        for invalid in (None, set(ids), dict.fromkeys(ids), bytes(ids), ids[:-1] + ["11"]):
            self.assertIsNone(home_exploration_item(invalid, {1: (8, 2)}, slot=1, rng=sampler))
        sampler.betavariate.assert_not_called()

    def test_only_the_designated_slot_competes(self):
        ids = [str(i) for i in range(11)]
        sampler = random.Random(42)
        results = [home_exploration_item(ids, {'9': (1000, 600), '10': (2, 1)}, slot=10, rng=sampler)
                   for _ in range(200)]
        self.assertEqual(set(results), {'9', '10'})
        self.assertGreater(results.count('9'), results.count('10'))
