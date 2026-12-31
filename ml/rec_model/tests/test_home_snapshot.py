from unittest import TestCase
from unittest.mock import patch

from ml.rec_model.inference import rank_team_request
from ml.rec_model.tests.test_new_products import fixture, sample_pool


class HomeSnapshotTests(TestCase):
    def test_invalid_count_outside_draw_keeps_unmarked_ranking(self):
        inputs = fixture(12)
        original = rank_team_request(**inputs)
        for pool in (None, sample_pool()):
            for counts in ({'999': [2, 3]}, {'999': [True, 0]}, {' ': [2, 0]}, {'1': [1, -1]}):
                with self.subTest(counts=counts, pool_enabled=pool is not None):
                    self.check_unchanged(inputs, original, pool, counts)

    def check_unchanged(self, inputs, original, pool, counts):
        with patch('ml.rec_model.exploration.random.betavariate', return_value=0.5) as draw:
            result = rank_team_request(**inputs, home_new_products=pool, home_exploration_counts=counts)
        self.assertEqual(result, original)
        draw.assert_not_called()
