"""Exercise the home slot through the online adapter and real candidate filters."""

import unittest
from unittest.mock import call, patch

from ml.rec_model import exploration

import online_ranking
import test_recommendation_input_parity as parity


class HomeExplorationRankingTests(unittest.TestCase):
    def setUp(self):
        _, _, rows, self.snapshot = parity.RecommendationInputParityTests().fixture(
            user='fixture-user', purchases=True)
        self.snapshot['screen_related_only'] = True
        self.snapshot['catalog'][11]['price'] = 0
        self.snapshot['catalog'][12]['price'] = None
        # Two direct interests and nine priced, unpurchased neighbors. The
        # remaining popularity-only candidates must never enter the draw.
        self.rows = {
            seed: [(item, weight) for item, weight in row if 10 <= item <= 20 or item == 50]
            for seed, row in rows.items()
        }
        self.bundle = parity.fixture_bundle(parity.CapturedPredictor())

    def rank(self, **overrides):
        return online_ranking.rank_recommendations(self.bundle, {**self.snapshot, **overrides}, self.rows)

    def test_full_eligible_order_and_winner_metadata_in_both_ranking_modes(self):
        for decision in ('recommend_hybrid', 'keep_rules'):
            with self.subTest(decision=decision):
                self.bundle = parity.fixture_bundle(parity.CapturedPredictor(), decision=decision)
                original = self.rank()
                incumbent = original['recommendations'][9]
                counts = {incumbent: [5, 2], '50': [100, 100]}
                with patch.object(exploration, 'home_exploration_item',
                                  wraps=exploration.home_exploration_item) as draw, patch.object(
                        exploration.random, 'betavariate', side_effect=[.2, .8]) as sample:
                    output = self.rank(exploration_counts=counts)
                ordered_ids = draw.call_args.args[0]
                draw.assert_called_once_with(ordered_ids, counts, slot=10)
                self.assertEqual(sample.call_args_list, [call(3, 4), call(1, 1)])
                self.assertEqual(list(ordered_ids[:10]), original['recommendations'])
                self.assertCountEqual(ordered_ids, map(str, [2, 3, 10, *range(13, 21)]))
                winner = ordered_ids[10]
                metadata = self.snapshot['catalog'][int(winner)]
                original['recommendations'][9] = winner
                original['items'][9] = {
                    'item_id': winner, 'rank': 10, 'is_exploration': True,
                    'reason': '최근 관심 상품과 함께 관심받은 상품',
                    'related_product_ids': ['2', '3', '4'], 'personalization_sources': ['cf'],
                    'brand': metadata['brand'], 'category': metadata['category'], 'price': metadata['price'],
                }
                self.assertEqual(output, original)

    def test_incumbent_draw_marks_only_slot_ten(self):
        expected = self.rank()
        counts = {expected['recommendations'][9]: [1, 1]}
        with patch.object(exploration.random, 'betavariate', side_effect=[.8, .2]):
            output = self.rank(exploration_counts=counts)
        expected['items'][9]['is_exploration'] = True
        self.assertEqual(output, expected)

    def test_empty_counts_call_selector_but_lookup_failure_does_not(self):
        original = self.rank()
        with patch.object(exploration, 'home_exploration_item', return_value=original['recommendations'][9]) as draw:
            self.assertEqual(self.rank(exploration_counts=None), original)
            draw.assert_not_called()
            first = self.rank(exploration_counts={})
            draw.assert_called_once_with(draw.call_args.args[0], {}, slot=10)
        original['items'][9]['is_exploration'] = True
        self.assertEqual(first, original)

    def test_absent_or_invalid_counts_keep_unmarked_ranking(self):
        original = self.rank()
        incumbent = original['recommendations'][9]
        for counts in (None, {incumbent: [1, 2]}):
            with self.subTest(counts=counts):
                self.assertEqual(self.rank(exploration_counts=counts), original)

    def test_rule_error_or_ineligible_selection_keeps_unmarked_ranking(self):
        original = self.rank()
        counts = {original['recommendations'][9]: [3, 1]}
        with patch.object(exploration, 'home_exploration_item',
                          side_effect=[RuntimeError(), original['recommendations'][0], '50', None]):
            for _ in range(4):
                self.assertEqual(self.rank(exploration_counts=counts), original)

    def test_only_personalized_home_with_more_than_ten_eligible_items_draws(self):
        with patch.object(exploration, 'home_exploration_item') as draw:
            for overrides in ({'page': 'list'}, {'page': 'detail', 'current_product_id': '4'},
                              {'screen_related_only': False}):
                with self.subTest(overrides=overrides):
                    self.assertEqual(self.rank(**overrides, exploration_counts={'10': [1, 1]}),
                                     self.rank(**overrides))
            for size in (10, 9):
                self.snapshot['catalog'][size + 10]['price'] = None
                original = self.rank()
                self.assertEqual(len(original['items']), size)
                self.assertEqual(self.rank(exploration_counts={'10': [1, 1]}), original)
            draw.assert_not_called()
