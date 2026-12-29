"""Synthetic examples for the optional home slot. No service calls."""

from dataclasses import replace
from unittest import TestCase
from unittest.mock import Mock, call, patch

import numpy as np
from reco.team_replay import load_policy

from ml.rec_model.candidates.team_prior_interest import TeamPriorInterest
from ml.rec_model.data_prep.team_sessions import iter_team_events
from ml.rec_model.exploration import home_exploration_item
from ml.rec_model.inference import rank_team_request
from ml.rec_model.price_policy import PriceState
from ml.rec_model.tests.test_team_training_parity import MIDNIGHT, fixture_event


def sample_pool():
    from ml.rec_model.candidates.new_products import Listing, NewProductPool

    listed = Listing(MIDNIGHT - 2, MIDNIGHT - 1, MIDNIGHT, True)
    return NewProductPool({302: listed}, since=MIDNIGHT - 10, price_ratio=1.5,
                          max_extra=1, prior_strength=10)


def fixture(size):
    state = PriceState({**load_policy(), 'direct_items': 0})
    event, = iter_team_events([fixture_event('view', MIDNIGHT, 201, 0, 'home')])
    state.observe(event)
    for item in [*range(1, size + 1), 302, 303]:
        state.metadata[item] = dict(state.metadata[201])
    reader = Mock(version='test-relation')
    reader.get_many.return_value = {201: [(pid, 1.) for pid in range(1, size + 1)]}
    return dict(state=state, event=event, relations=reader, rec_model_version='test-model',
                prior_interest=TeamPriorInterest('view', 1, 'home', MIDNIGHT, {}),
                personalized_only=True, current_events=[event], user_purchases=(), browser_purchases=())


def last_wins(inputs, counts, pool):
    # Every draw is larger than the previous draw, so the last eligible ID wins.
    with patch('ml.rec_model.exploration.random.betavariate', side_effect=range(1, 200)) as draw:
        result = rank_team_request(**inputs, home_new_products=pool, home_exploration_counts=counts)
    return result, draw


class HomeProductTests(TestCase):
    def test_offer_for_ten_and_full_rankings_with_all_three_valid_item_maps(self):
        for size in (10, 100):
            inputs = fixture(size)
            baseline = rank_team_request(**inputs)
            for counts in ({}, {'302': [0, 0]}, {'999': [10, 2]}):
                with self.subTest(size=size, counts=counts):
                    self.check_offer(inputs, baseline, counts)

    def check_offer(self, inputs, baseline, counts):
        result, draw = last_wins(inputs, counts, sample_pool())
        self.assertEqual(result['items'][:9], baseline['items'][:9])
        self.assertEqual(result['candidate_count'], baseline['candidate_count'])
        self.assertEqual(result['feature_count'], 18)
        self.assertEqual(len(result['items']), 10)
        last = result['items'][9]
        self.assertEqual((last['item_id'], last['rank'], last['is_exploration']), (302, 10, True))
        self.assertEqual(last['personalization_sources'], ['product_metadata'])
        self.assertEqual(last['related_product_ids'], [201])
        self.assertEqual(draw.call_args, call(2., 8.) if '999' in counts else call(1, 1))

    def test_hybrid_ranker_does_not_score_supplements(self):
        inputs = fixture(10)
        booster = Mock()
        booster.predict.side_effect = lambda features, **kw: np.arange(len(features))
        inputs.update(mode='hybrid', booster=booster, ranker_version='test-ranker')
        baseline = rank_team_request(**inputs)
        features = booster.predict.call_args.args[0].copy()
        result, _ = last_wins(inputs, {}, sample_pool())
        self.assertEqual(booster.predict.call_count, 2)
        self.assertEqual(features.shape, (baseline['candidate_count'], 18))
        np.testing.assert_array_equal(booster.predict.call_args.args[0], features)
        self.assertEqual(result['items'][:9], baseline['items'][:9])
        self.assertEqual(result['items'][-1]['item_id'], 302)

    def test_catalog_only_item_outside_original_matrix_can_enter_the_draw(self):
        inputs = fixture(10)
        inputs['state'].c['candidate_limit'] = 10
        baseline = rank_team_request(**inputs)
        self.assertEqual(baseline['candidate_count'], 10)
        self.check_offer(inputs, baseline, {})

    def test_no_draw_for_lookup_failure_short_list_or_unrelated_screen(self):
        for n, counts, personal in [(100, None, True), (9, {}, True), (10, {}, False)]:
            with self.subTest(n=n, counts=counts, personal=personal):
                inputs = fixture(n)
                inputs['personalized_only'] = personal
                result, draw = last_wins(inputs, counts, sample_pool())
                self.assertEqual(result, rank_team_request(**inputs))
                draw.assert_not_called()

    def test_exclude_future_or_inactive_products_and_outdated_registration(self):
        pool = sample_pool()
        for change in ({'observed_at': MIDNIGHT + 1}, {'published_at': MIDNIGHT + 1},
                       {'listed_at': MIDNIGHT + 1}, {'active': False}, {'active': 1},
                       {'listed_at': MIDNIGHT - 11}, {'published_at': None}):
            with self.subTest(change=change):
                row = replace(pool.products[302], **change)
                self.assert_kept(fixture(10), replace(pool, products={302: row}))

    def assert_kept(self, inputs, pool):
        result, draw = last_wins(inputs, {}, pool)
        self.assertEqual(result, rank_team_request(**inputs))
        draw.assert_not_called()

    def test_exclude_invalid_price_or_category_and_unavailable_catalog_row(self):
        for change in ({'price': 0}, {'price': None}, {'price': float('nan')}, {'price': 15.01},
                       {'category': 'other-category'}, {'as_of': MIDNIGHT + 1}, None):
            with self.subTest(change=change):
                inputs = fixture(10)
                catalog = inputs['state'].metadata
                if change is None:
                    del catalog[302]
                else:
                    catalog[302].update(change)
                self.assert_kept(inputs, sample_pool())

    def test_exclude_purchases_and_repeated_candidates(self):
        for key in ('user_purchases', 'browser_purchases'):
            inputs = fixture(10)
            inputs[key] = ['302']
            self.assert_kept(inputs, sample_pool())
        pool = sample_pool()
        self.assert_kept(fixture(10), replace(pool, products=dict.fromkeys([10, 201], pool.products[302])))

    def test_prefer_same_known_brand_before_price_and_limit_extra_candidates(self):
        inputs = fixture(10)
        inputs['state'].metadata[303]['brand'] = 'another'
        inputs['state'].metadata[302]['price'] = 15.
        pool = sample_pool()
        rows = dict.fromkeys([303, 302], pool.products[302])
        result, draw = last_wins(inputs, {}, replace(pool, products=rows))
        self.assertEqual(result['items'][9]['item_id'], 302)
        self.assertEqual(draw.call_count, 2)

    def test_same_price_ratio_uses_distinct_buyers_then_product_id(self):
        pool = sample_pool()
        rows = dict.fromkeys([303, 302], pool.products[302])
        for buyers, expected in [((2, 1), 302), ((1, 2), 303), ((1, 1), 302)]:
            with self.subTest(buyers=buyers):
                inputs = fixture(10)
                state = inputs['state']
                state.metadata[302]['price'] = 8.
                state.metadata[303]['price'] = 12.5
                state.popularity[302], state.popularity[303] = buyers
                result, _ = last_wins(inputs, {}, replace(pool, products=rows))
                self.assertEqual(result['items'][9]['item_id'], expected)

    def test_decimal_price_ratio_includes_boundary_and_excludes_above_it(self):
        inputs = fixture(10)
        catalog = inputs['state'].metadata
        catalog[201]['price'] = .30
        catalog[302]['price'] = .45
        result, _ = last_wins(inputs, {}, sample_pool())
        self.assertEqual(result['items'][9]['item_id'], 302)
        catalog[302]['price'] = .45001
        self.assert_kept(inputs, sample_pool())

    def test_publication_as_of_feature_read_after_last_session_action(self):
        inputs = fixture(10)
        at = MIDNIGHT + 30
        inputs.update(feature_read_at=at, prior_interest=replace(inputs['prior_interest'], as_of=at))
        inputs['state'].metadata[302]['as_of'] = at
        pool = sample_pool()
        row = replace(pool.products[302], listed_at=at, published_at=at, observed_at=at)
        result, _ = last_wins(inputs, {}, replace(pool, since=at, products={302: row}))
        self.assertEqual(result['items'][9]['item_id'], 302)
        future = replace(row, observed_at=at + 1)
        self.assert_kept(inputs, replace(pool, products={302: future}))

    def test_unusable_window_keeps_all_original_items_even_with_a_full_ranking(self):
        inputs = fixture(100)
        baseline = rank_team_request(**inputs)
        for counts in ({'': [5, 2]}, {'  ': [5, 2]}, {'999': [5, 6]}):
            with self.subTest(counts=counts):
                result, draw = last_wins(inputs, counts, sample_pool())
                self.assertEqual(result, baseline)
                draw.assert_not_called()

    def test_no_metadata_override_when_incumbent_wins(self):
        inputs = fixture(10)
        expected = rank_team_request(**inputs)
        expected['items'][9]['is_exploration'] = True
        with patch('ml.rec_model.exploration.random.betavariate', side_effect=[.9, .1]):
            result = rank_team_request(**inputs, home_new_products=sample_pool(), home_exploration_counts={})
        self.assertEqual(result, expected)

    def test_malformed_pool_or_invalid_policy_never_breaks_a_valid_ranking(self):
        pool = sample_pool()
        for change in ({'since': MIDNIGHT + 1}, {'price_ratio': float('inf')}, {'max_extra': 0},
                       {'prior_strength': True}, {'products': {'302': pool.products[302]}}):
            with self.subTest(change=change):
                self.assert_kept(fixture(10), replace(pool, **change))


def display_pool(**changes):
    from ml.rec_model.candidates.new_products import DisplayProduct

    pool = sample_pool()
    display = DisplayProduct('fixture', 'fixture', 12.5, MIDNIGHT, 0)
    return replace(pool, products={302: replace(pool.products[302], display=replace(display, **changes))})


def without_product(size=10):
    inputs = fixture(size)
    del inputs['state'].metadata[302]
    return inputs


class SeparateDisplayTests(TestCase):
    def test_default_anchor_map_and_existing_display_contract_are_preserved(self):
        from ml.rec_model.candidates.new_products import additions

        inputs = without_product()
        self.assertEqual(additions(display_pool(), inputs['state'], inputs, range(1, 11)), {302: 201})
        inputs = fixture(10)
        baseline, _ = last_wins(inputs, {}, sample_pool())
        result, _ = last_wins(inputs, {}, display_pool(price=0, category='different'))
        self.assertEqual(result, baseline)
        self.assertEqual(result['items'][9]['item_id'], 302)
        self.assertNotIn('price', result['items'][9])

    def test_missing_product_never_enters_the_ranker_or_catalog_fallback(self):
        from ml.rec_model import inference

        inputs = without_product()
        booster = Mock()
        booster.predict.side_effect = lambda matrix, **kwargs: np.arange(len(matrix))
        inputs.update(mode='hybrid', booster=booster, ranker_version='test-ranker')
        baseline = rank_team_request(**inputs)
        features = booster.predict.call_args.args[0].copy()
        with patch.object(inference, 'request_team_candidates', wraps=inference.request_team_candidates) as build:
            result, _ = last_wins(inputs, {}, display_pool())
        build.assert_called_once()
        self.assertEqual(features.shape, (11, 18))
        np.testing.assert_array_equal(booster.predict.call_args.args[0], features)
        self.assertEqual(result['candidate_count'], baseline['candidate_count'])
        self.assertEqual(result['items'][:9], baseline['items'][:9])
        self.assertEqual(result['items'][9]['item_id'], 302)
        self.assertNotIn(302, inputs['state'].metadata)
        self.assertNotIn(302, inputs['state'].popularity)
        self.assertEqual(rank_team_request(**inputs), baseline)

    def test_selected_external_product_has_only_the_three_extra_display_fields(self):
        for size in (10, 100):
            with self.subTest(size=size):
                inputs = without_product(size)
                inputs['state'].c['candidate_limit'] = size
                result, _ = last_wins(inputs, {'999': [5, 1]}, display_pool())
                self.assertEqual(result['candidate_count'], size)
                self.assertEqual(result['items'][9], {
                    'item_id': 302, 'rank': 10, 'reason': '최근 관심 상품과 비슷한 신상품',
                    'personalization_sources': ['product_metadata'], 'related_product_ids': [201],
                    'is_exploration': True, 'category': 'fixture', 'brand': 'fixture', 'price': 12.5,
                })

    def test_invalid_external_snapshot_is_not_used(self):
        for change in ({'price': 0}, {'price': float('nan')}, {'price': 15.01}, {'category': 'other'},
                       {'brand': None}, {'as_of': MIDNIGHT + 1}, {'as_of': None}, {'buyers_7d': -1},
                       {'buyers_7d': True}):
            with self.subTest(change=change):
                inputs = without_product()
                result, draw = last_wins(inputs, {}, display_pool(**change))
                self.assertEqual(result, rank_team_request(**inputs))
                draw.assert_not_called()

    def test_external_row_cannot_repair_an_invalid_pinned_price(self):
        inputs = fixture(10)
        inputs['state'].metadata[302]['price'] = None
        result, draw = last_wins(inputs, {}, display_pool())
        self.assertEqual(result, rank_team_request(**inputs))
        draw.assert_not_called()

    def test_buyer_count_breaks_ties_without_changing_popularity(self):
        inputs = without_product()
        state = inputs['state']
        state.metadata[303]['price'] = 12.5
        state.popularity[303] = 2
        for buyers, expected in [(1, 303), (3, 302)]:
            with self.subTest(buyers=buyers):
                pool = display_pool(buyers_7d=buyers)
                both = replace(pool, products={**pool.products, 303: sample_pool().products[302]})
                result, _ = last_wins(inputs, {}, both)
                self.assertEqual(result['items'][9]['item_id'], expected)
                self.assertNotIn(302, state.popularity)

    def test_purchase_exclusion_and_failed_lookup_also_apply_to_external_rows(self):
        for counts, purchased in [(None, ()), ({}, ('302',))]:
            inputs = without_product()
            inputs['browser_purchases'] = purchased
            result, draw = last_wins(inputs, counts, display_pool())
            self.assertEqual(result, rank_team_request(**inputs))
            draw.assert_not_called()

    def test_external_metadata_is_not_attached_to_the_incumbent(self):
        inputs = without_product()
        expected = rank_team_request(**inputs)
        expected['items'][9]['is_exploration'] = True
        with patch('ml.rec_model.exploration.random.betavariate', side_effect=[.9, .1]):
            result = rank_team_request(**inputs, home_new_products=display_pool(), home_exploration_counts={})
        self.assertEqual(result, expected)


class AveragePriorTests(TestCase):
    def select(self, counts, sampler):
        return home_exploration_item(list(range(1, 12)), counts, slot=10,
                                     prior_strength=10., rng=sampler)

    def test_average_weights_by_exposures_including_non_candidates(self):
        sampler = Mock()
        sampler.betavariate.side_effect = [.2, .5]
        self.assertEqual(self.select({10: (1, 1), 90: (9, 1)}, sampler), 11)
        self.assertEqual(sampler.betavariate.call_args_list, [call(3., 8.), call(2., 8.)])

    def test_invalid_unrelated_product_counts_invalidate_the_window(self):
        for value in ((4, 5), (True, 0), (3, -1), 'invalid'):
            sampler = Mock()
            self.assertIsNone(self.select({99: value}, sampler))
            sampler.betavariate.assert_not_called()

    def test_click_changes_posterior_and_unseen_mean(self):
        for clicks in (1, 2):
            sampler = Mock()
            sampler.betavariate.side_effect = [.3, .2]
            self.select({10: [10, clicks]}, sampler)
            self.assertEqual(sampler.betavariate.call_args_list,
                             [call(2 * clicks, 2 * (10 - clicks)), call(clicks, 10 - clicks)])

    def test_one_miss_uses_the_same_window_prior_as_unseen(self):
        sampler = Mock()
        sampler.betavariate.side_effect = [.1, .2]
        self.assertEqual(self.select({10: (1, 0), 90: (99, 2)}, sampler), 11)
        self.assertEqual(sampler.betavariate.call_args_list, [call(.2, 10.8), call(.2, 9.8)])

    def test_zero_clicks_keeps_unseen_eligible_and_counts_misses(self):
        sampler = Mock()
        sampler.betavariate.side_effect = [.1, .2]
        self.assertEqual(self.select({10: (10, 0), 11: (0, 0)}, sampler), 11)
        self.assertEqual(sampler.betavariate.call_args_list, [call(1, 11), call(1, 1)])

    def test_all_clicks_breaks_the_tie_without_invalid_beta_parameters(self):
        for scores, expected in [([.1, .2], 11), ([.2, .1], 10)]:
            sampler = Mock()
            sampler.betavariate.side_effect = scores
            self.assertEqual(self.select({10: (10, 10)}, sampler), expected)
            self.assertEqual(sampler.betavariate.call_args_list, [call(1, 1), call(1, 1)])
