"""Local display fixtures only. No training, serving, or team evaluation."""
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

import numpy as np
from reco.team_replay import load_policy

from ml.rec_model.candidates.team_prior_interest import TeamPriorInterest
from ml.rec_model.data_prep.team_sessions import iter_team_events
from ml.rec_model.evaluation.comparison import compare_display_prices
from ml.rec_model.evaluation.display_prices import compare_file
from ml.rec_model.serving_selection import digest
from ml.rec_model.inference import has_display_price, priced_items, rank_team_request
from ml.rec_model.price_policy import PriceState
from ml.rec_model.tests.test_team_training_parity import MIDNIGHT, fixture_event


class Relations(dict):
    version = 'fixture-relations'


class DisplayPriceTests(unittest.TestCase):
    def rank(self, prices, *, mode='rules', personalized=True, purchased=(), limit=10, capture=None):
        state = PriceState({**load_policy(), 'recommendation_limit': limit})
        rows = [fixture_event(str(pid), MIDNIGHT - 1, pid, 0, 'catalog', user=2, price=price)
                for pid, price in enumerate(prices, 1)]
        rows += [fixture_event('popular', MIDNIGHT - 1, 80, 2, 'catalog', user=2),
                 fixture_event('request', MIDNIGHT, 90, 0, 'home')]
        for event in iter_team_events(rows):
            state.observe(event)
        relations = Relations({90: [(i, .5) for i in range(1, len(prices) + 1)]})
        booster = Mock()
        booster.predict.side_effect = lambda features, **kw: np.arange(len(features))
        result = rank_team_request(state, event, relations, mode=mode, rec_model_version='fixture',
            booster=booster, ranker_version='test-ranker', personalized_only=personalized,
            inspect_display_order=capture,
            prior_interest=TeamPriorInterest('request', 1, 'home', MIDNIGHT, {}),
            current_events=[event], user_purchases=purchased, browser_purchases=())
        self.assertEqual([item['rank'] for item in result['items']], list(range(1, len(result['items']) + 1)))
        if mode == 'hybrid':
            self.assertEqual(booster.predict.call_args.args[0].shape, (result['candidate_count'], 18))
        return result

    def test_personalized_filter_precedes_limit_and_preserves_both_orders(self):
        for mode in ('rules', 'hybrid'):
            with self.subTest(mode=mode):
                result = self.rank([0, None] + [10.] * 10 + [None, 0], mode=mode)
                ordered = list(range(3, 13))
                self.assertEqual([i['item_id'] for i in result['items']], ordered if mode == 'rules' else ordered[::-1])
                self.assertEqual(result['candidate_count'], 15)
                self.assertTrue(all(i['related_product_ids'] == [90] for i in result['items']))

    def test_personalized_shelf_keeps_only_available_items_at_every_size(self):
        for mode in ('rules', 'hybrid'):
            for n in range(1, 10):
                with self.subTest(mode=mode, available=n):
                    result = self.rank([0, None] + [1.] * n + [0, None], mode=mode)
                    expected = list(range(3, 3 + n))
                    if mode == 'hybrid':
                        expected.reverse()
                    self.assertEqual([item['item_id'] for item in result['items']], expected)

    def test_short_or_empty_shelf_never_restores_purchases_or_popularity(self):
        prices = [0, None, .01, 1, 2]
        result = self.rank(prices, purchased=[4])
        self.assertEqual([i['item_id'] for i in result['items']], [3, 5])
        self.assertEqual(len(self.rank(prices, limit=1)['items']), 1)
        self.assertEqual(self.rank([0, None])['items'], [])
        self.assertEqual([i['item_id'] for i in self.rank([0, None], personalized=False)['items']], [80, 1, 2])

    def test_full_display_order_is_observed_without_reordering_or_exposing_it(self):
        prices = [None, 0] + [1.0] * 12
        for mode in ('rules', 'hybrid'):
            orders = []
            result = self.rank(prices, mode=mode, purchased=[3], capture=orders.append)
            self.assertEqual(result, self.rank(prices, mode=mode, purchased=[3]))
            self.assertEqual(len(orders), 1)
            self.assertEqual(set(orders[0]), set(range(1, 15)) - {3})
            self.assertIsInstance(orders[0], tuple)
            filtered = [x for x in orders[0] if prices[x - 1]][:10]
            self.assertEqual(filtered, [i['item_id'] for i in result['items']])
        with self.assertRaises(ValueError):
            self.rank(prices, personalized=False, capture=orders.append)

    def test_latest_catalog_price_wins_over_an_earlier_cart(self):
        state = PriceState(load_policy())
        cart, update = iter_team_events([fixture_event('cart', MIDNIGHT, 10, 1, 'home', price=10.),
                                        fixture_event('update', MIDNIGHT + 1, 10, 0, 'other', user=2, price=0)])
        state.observe(cart)
        state.observe(update)
        result = rank_team_request(state, cart, Relations(), rec_model_version='fixture', personalized_only=True,
            prior_interest=TeamPriorInterest('cart', 1, 'home', update.ts, {}), feature_read_at=update.ts,
            current_events=[cart], user_purchases=(), browser_purchases=())
        self.assertEqual(result['items'], [])
        self.assertEqual(result['candidate_count'], 1)
        with self.assertRaisesRegex(ValueError, 'replay read time'):
            rank_team_request(state, cart, Relations(), rec_model_version='fixture', personalized_only=True,
                prior_interest=TeamPriorInterest('cart', 1, 'home', cart.ts, {}),
                current_events=[cart], user_purchases=(), browser_purchases=())

    def test_display_price_contract(self):
        for price in (None, '', 0, -1, True, float('nan'), float('inf')):
            with self.subTest(price=price):
                self.assertFalse(has_display_price(price))
        self.assertTrue(has_display_price(.01))
        self.assertEqual(priced_items([1, 2, 3], {1: {}, 3: {'price': 1.}}), [3])

    def test_complete_pre_price_order_is_not_a_candidate_set_or_top_ten(self):
        ids = list(range(1, 12))
        row = dict(request_id='a', user='1', eligible_purchase_ids=['11'], feature_read_at=MIDNIGHT,
                   rec_model_version='fixture', retriever_version='rel', ranking_mode='item_neighbors',
                   candidate_ids=ids[::-1], ranked_ids=ids[:10])
        catalog = {str(i): {'price': None if i == 1 else 1, 'as_of': MIDNIGHT} for i in ids}
        report = compare_display_prices([(row, ids, catalog)])
        self.assertEqual(report['before']['recall_at_10'], 0.)
        self.assertEqual(report['after']['recall_at_10'], 1.)
        for invalid in (ids[:10], ids[::-1], set(ids), {i: i for i in ids}, '123'):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                compare_display_prices([(row, invalid, catalog)])

    def test_blank_product_does_not_count_as_a_purchase_or_candidate(self):
        row = dict(request_id='a', user='1', feature_read_at=MIDNIGHT,
                   rec_model_version='fixture', retriever_version='rel', ranking_mode='item_neighbors')
        for ordered, truth in ((['1'], [' ']), ([' '], ['1'])):
            catalog = {ordered[0]: {'price': 1, 'as_of': MIDNIGHT}}
            with self.subTest(ordered=ordered, truth=truth), self.assertRaisesRegex(ValueError, 'Blank product'):
                compare_display_prices([(dict(row, eligible_purchase_ids=truth), ordered, catalog)])

    def test_missing_price_evidence_is_not_an_explicit_no_price_observation(self):
        row = dict(request_id='a', user='1', eligible_purchase_ids=[1], feature_read_at=MIDNIGHT,
                   rec_model_version='fixture', retriever_version='rel', ranking_mode='item_neighbors')
        empty = {'price': None, 'as_of': MIDNIGHT}
        report = compare_display_prices([(row, [1], {'1': empty})])
        self.assertEqual(report['after']['recall_at_10'], 0.)
        for catalog in ({}, {1: {'as_of': MIDNIGHT}}, {1: {'price': 0}}, {1: empty, '1': empty}):
            with self.subTest(catalog=catalog), self.assertRaises(ValueError):
                compare_display_prices([(row, [1], catalog)])

    def test_same_truth_and_empty_results_are_counted_in_both_scores(self):
        row = dict(request_id='a', user='1', eligible_purchase_ids=['11'], feature_read_at=MIDNIGHT,
                   rec_model_version='fixture', retriever_version='rel', ranking_mode='item_neighbors')
        catalog = {i: {'price': 0 if i == 1 else 1, 'as_of': MIDNIGHT} for i in range(1, 12)}
        report = compare_display_prices([
            (row, range(1, 12), catalog),
            (dict(row, request_id='b', eligible_purchase_ids=['1']), [1], catalog),
            (dict(row, request_id='c', eligible_purchase_ids=[]), [1], catalog)])
        self.assertEqual((report['requests'], report['with_truth']), (3, 2))
        self.assertEqual(report['before'], {'recall_at_10': .5, 'ndcg_at_10': .5})
        self.assertEqual(report['after']['recall_at_10'], .5)
        self.assertAlmostEqual(report['after']['ndcg_at_10'], .5 / np.log2(11))
        self.assertEqual(row['eligible_purchase_ids'], ['11'])
        for changed in (row, dict(row, request_id='b', rec_model_version='another')):
            with self.assertRaises(ValueError):
                compare_display_prices([(row, [1], catalog), (changed, [1], catalog)])
        with self.assertRaisesRegex(ValueError, 'replay read time'):
            compare_display_prices([(dict(row, feature_read_at=MIDNIGHT - 1), [1], catalog)])
        with self.assertRaisesRegex(ValueError, 'Duplicate product'):
            compare_display_prices([(dict(row, eligible_purchase_ids=[1, '1']), [1], catalog)])

    def test_pinned_full_order_and_actual_response_are_distinct_checks(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "evidence.jsonl"
            ids = [str(i) for i in range(1, 13)]
            catalog = {p: dict(price=0 if p == "1" else 9, as_of=MIDNIGHT) for p in ids}
            common = dict(request_id="fixture", rec_model_version="fixture", retriever_version="r",
                          ranking_mode="item_neighbors")
            row = dict(**common, recommendation_basis="product_relations", user="1",
                       candidate_ids=ids[::-1], ordered_ids=ids, ranked_ids=ids[:10],
                       feature_read_at=MIDNIGHT, eligible_purchase_ids=["11"], catalog=catalog)
            def run():
                path.write_bytes((json.dumps(row) + "\n").encode())
                return compare_file(path, digest(path), basis="product_relations")
            result = run()
            self.assertEqual(result["checked_responses"], 0)
            self.assertEqual(result["after_coverage"]["refilled"], 1)
            with self.assertRaises(ValueError):
                compare_file(path, "0" * 64, basis="product_relations")
            with self.assertRaises(ValueError):
                compare_file(path, digest(path), basis="personalized")
            # The web detail endpoint reports item_neighbors, without recommendation_basis.
            row["response"] = dict(**common, status="ok", is_fallback=False, recommendations=ids[1:11],
                                   feature_read_at=datetime.fromtimestamp(MIDNIGHT, timezone.utc).isoformat(),
                                   items=[dict(item_id=p, price=9, rank=i) for i, p in enumerate(ids[1:11], 1)])
            self.assertEqual(run()["checked_response_items"], 10)
            row["response"]["items"][0]["price"] = 0
            with self.assertRaisesRegex(ValueError, "price differs"):
                run()
            row["response"]["items"][0]["price"] = 9
            row["response"]["is_fallback"] = True
            with self.assertRaisesRegex(ValueError, "differ"):
                run()
            del row["response"]
            catalog["1"]["price"] = "unknown"
            with self.assertRaisesRegex(ValueError, "Invalid price"):
                run()
