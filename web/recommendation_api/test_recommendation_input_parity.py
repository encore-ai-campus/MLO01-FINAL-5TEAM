"""Synthetic input parity against the deployed team's real training functions.

Run in an API image with /opt/team and /opt/team/data-pipeline on PYTHONPATH.
These fixtures compare 100 x 18 float32 inputs; they do not retrain a model,
read team services, or certify parity for the complete registered training set.
"""
from collections import Counter
from datetime import datetime, timezone
from hashlib import sha256
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from ml.rec_model import inference
from ml.rec_model.price_policy import PriceState
from reco.core import Event, FEATURES
from reco.pipeline import generate, pack_rank_data

from online_features import build_team_prior_interest, parse_session_events
from online_ranking import rank_recommendations
from serving_tasks import PersonalizationSkipped


FEATURE_ORDER = [
    "cf_score", "cf_rank", "source_cf", "source_session", "source_popular",
    "session_viewed", "session_carted", "session_views", "session_carts",
    "session_elapsed_log", "session_actions_log", "category_affinity", "brand_affinity",
    "price_distance", "price_missing", "purchase_popularity_log",
    "last_item_gap_log", "history_size_log",
]
POLICY = {
    "history_days": 7, "purchase_exclusion_days": 30, "half_life_hours": 24,
    "history_items": 20, "direct_items": 20, "neighbors_per_item": 100,
    "candidate_limit": 100, "recommendation_limit": 10, "request_weights": [1, 1, 1],
    "session_gap_seconds": 1800, "session_gap_boundary": "over",
    "demo_prior_visit_candidate_limit": 10,
    "ranking_mode": "cart_recent_purchase_popularity",
    "demo_ranking_mode": "protected_interest_then_lightgbm",
}


def fixture_bundle(predictor, *, decision='recommend_hybrid'):
    """Supply the reviewed-selection contract for the synthetic model fixture."""
    model_hash = 'a' * 64
    policy_hash = sha256(json.dumps(POLICY, sort_keys=True).encode()).hexdigest()
    rules = decision == 'keep_rules'
    selection = {
        'scope': 'evaluated_serving_ranking_selection', 'decision': decision,
        'mode': 'rules' if rules else 'hybrid',
        'ranking_mode': POLICY['ranking_mode' if rules else 'demo_ranking_mode'],
        'comparison_sha256': 'c' * 64, 'model_sha256': model_hash,
        'policy_sha256': policy_hash, 'retriever_version': 'fixture-cf',
    }
    return SimpleNamespace(
        assets=SimpleNamespace(policy=dict(POLICY), selection=selection,
                               model_sha256=model_hash, policy_sha256=policy_hash,
                               predictor=lambda: predictor),
        version=SimpleNamespace(retriever_version='fixture-cf', rec_model_version='fixture-rec',
                                ranker_version=model_hash),
    )


class CapturedPredictor:
    def __init__(self):
        self.matrix = None

    def predict(self, matrix, **kwargs):
        self.matrix = matrix.copy()
        return np.arange(matrix.shape[0], dtype=np.float32)


class RecommendationInputParityTests(unittest.TestCase):
    def fixture(self, *, user=None, history=False, purchases=False, missing_prices=False):
        at = int(datetime(2019, 11, 5, 12, tzinfo=timezone.utc).timestamp())
        session = "fixture-current"
        catalog = {
            product: {
                "category": f"category-{product % 3}", "brand": f"brand-{product % 5}",
                "price": (None if product % 7 == 0 else 0 if product % 11 == 0 else float(product + 10))
                         if missing_prices else float(product + 10),
                "as_of": datetime.fromtimestamp(at - 100, timezone.utc).isoformat(),
            }
            for product in range(1, 151)
        }
        if missing_prices:
            catalog[4]["price"] = 0

        def event(ident, product, action, timestamp, owner_session, order=0):
            meta = catalog[product]
            return Event(
                event_id=ident, ts=timestamp, row_no=order + 1, source="synthetic",
                user=user, item=product, action=action, category=meta["category"],
                brand=meta["brand"], price=meta["price"], raw_session="fixture-browser",
                session=owner_session, order=order,
            )

        current = [
            event("current-1", 2, 0, at - 30, session, 0),
            event("current-2", 2, 0, at - 20, session, 1),
            event("current-3", 3, 1, at - 10, session, 2),
            event("current-4", 4, 0, at, session, 3),
        ]
        previous = [
            event("previous-cart", 2, 1, at - 3600, "fixture-previous"),
            event("previous-view", 5, 0, at - 3500, "fixture-previous"),
        ] if history else []
        bought = [
            event("old-purchase", 50, 2, at - 10 * 86400, "fixture-purchase"),
            event("expired-purchase", 51, 2, at - 30 * 86400, "fixture-expired"),
        ] if purchases else []
        offline = PriceState(dict(POLICY))
        offline.metadata.update({
            product: {key: (None if key == "price" and value == 0 else value)
                      for key, value in meta.items() if key != "as_of"}
            for product, meta in catalog.items()
        })
        for observed in sorted([*bought, *previous, *current], key=lambda item: item.ts):
            offline.observe(observed)
        popularity = {product: (product % 9) + 1 for product in catalog}
        offline.popularity = Counter(popularity)
        # Every seed has enough candidates; history interest already appears in the baseline.
        relations = {
            seed: [(item, (151 - item) / 150) for item in range(1, 151) if item != seed]
            for seed in (2, 3, 4, 5)
        }
        raw_events = [{
            "event_id": item.event_id, "product_id": str(item.item),
            "event_type": ("view", "cart", "purchase")[item.action],
            "occurred_at": datetime.fromtimestamp(item.ts, timezone.utc).isoformat(),
            "event_seq": item.row_no, "source": item.source, "user_id": user,
            "session_id": session, "session_start_event_id": session,
            "raw_session_id": item.raw_session,
        } for item in current]
        parsed = parse_session_events(raw_events)
        prior = [
            {"product_id": 2, "views": 0, "carted": True,
             "event_time_utc": datetime.fromtimestamp(at - 3600, timezone.utc).isoformat()},
            {"product_id": 5, "views": 1, "carted": False,
             "event_time_utc": datetime.fromtimestamp(at - 3500, timezone.utc).isoformat()},
        ] if history else []
        read_at = datetime.fromtimestamp(at, timezone.utc)
        snapshot = {
            "feature_read_at": read_at, "catalog": catalog, "purchase_popularity": popularity,
            "current_events": parsed, "session_id": session, "raw_session_id": "fixture-browser",
            "page": "home", "current_product_id": None, "prior_interest": prior,
            "team_prior_interest": build_team_prior_interest(parsed[-1], prior, read_at),
            "user_purchases": [50] if purchases and user is not None else [],
            "browser_purchases": [50] if purchases else [],
            "feature_revision": "fixture:0:4", "feature_as_of_at": read_at.isoformat(),
            "as_of": read_at.isoformat(), "available_at": read_at.isoformat(),
        }
        return offline, current[-1], relations, snapshot

    def assert_parity(self, **options):
        offline, event, relations, snapshot = self.fixture(**options)
        # This is the real training generator and its actual rank-data packaging path.
        query = generate(offline, event, relations, tuple(POLICY["request_weights"]))
        train_matrix, labels, groups = pack_rank_data([
            {**query, "truth": {query["items"][0]}},
        ])
        predictor = CapturedPredictor()
        bundle = fixture_bundle(predictor)
        serving_queries = []
        original = inference.request_team_candidates

        def capture(*args, **kwargs):
            result = original(*args, **kwargs)
            serving_queries.append(result)
            return result

        with patch.object(inference, "request_team_candidates", side_effect=capture):
            output = rank_recommendations(bundle, snapshot, relations)
        self.assertEqual(FEATURES, FEATURE_ORDER)
        self.assertEqual(train_matrix.shape, (100, 18))
        self.assertEqual(predictor.matrix.shape, (100, 18))
        self.assertEqual(train_matrix.dtype, np.dtype("float32"))
        self.assertEqual(predictor.matrix.dtype, np.dtype("float32"))
        self.assertEqual(groups, [100])
        self.assertEqual(int(labels.sum()), 1)
        self.assertEqual(serving_queries[0]["items"], query["items"])
        np.testing.assert_array_equal(predictor.matrix, train_matrix)
        self.assertEqual((output["candidate_count"], output["feature_count"]), (100, 18))
        self.assertNotIn(4, query["items"])
        self.assertEqual(len(output["recommendations"]), 10)
        return query, predictor.matrix

    def test_anonymous_current_session_matrix_matches_training(self):
        self.assert_parity()

    def test_prior_cart_repeated_views_and_purchase_exclusion_match_training(self):
        query, matrix = self.assert_parity(user="fixture-user", history=True, purchases=True)
        self.assertNotIn(50, query["items"])
        self.assertIn(51, query["items"])
        self.assertIn(2, query["items"])
        self.assertGreater(matrix[query["items"].index(2), FEATURE_ORDER.index("session_views")], 0)

    def test_zero_and_missing_prices_match_training_policy(self):
        query, matrix = self.assert_parity(missing_prices=True)
        self.assertGreater(int(np.count_nonzero(matrix[:, FEATURE_ORDER.index("price_missing")])), 0)

    def test_future_catalog_and_event_are_rejected_before_model_prediction(self):
        for invalid in ("catalog", "event"):
            with self.subTest(invalid=invalid):
                _, _, relations, snapshot = self.fixture()
                future = snapshot["feature_read_at"].timestamp() + 1
                if invalid == "catalog":
                    snapshot["catalog"][1]["as_of"] = datetime.fromtimestamp(future, timezone.utc).isoformat()
                else:
                    snapshot["current_events"][-1]["ts"] = int(future)
                predictor = CapturedPredictor()
                bundle = fixture_bundle(predictor)
                with self.assertRaises(PersonalizationSkipped) as error:
                    rank_recommendations(bundle, snapshot, relations)
                self.assertEqual(error.exception.reason, "ranking_inputs_unavailable")
                self.assertIsNone(predictor.matrix)
