"""Disposable Redis session for the local load probe.

The session reader, recovery checks and ranking run in the API. We seed the
session directly and use synthetic model files, relations, catalog and counts.
"""
import json
from unittest.mock import patch

from online_session import interest_item_ids, read_session_inputs
import test_compatibility as compat


async def prepare_recommendations(case, cache, clock_at):
    run = case.run_id
    group = f"home-{run}"
    raw, session = f"load-{group}-1", f"load:{group}:1"
    user = f"load-{group}"
    revision = f"{run}:0:1"
    event = {
        "source": "loadtest", "sequence": 1, "event_id": session, "session_id": session,
        "raw_session_id": raw, "user_id": user, "occurred_at": clock_at,
        "event_type": "view", "product_id": "2",
    }
    key = f"rec:feat:session:{session}"
    async with cache.pipeline(transaction=True) as pipe:
        pipe.hset(f"rec:feat:current_session:{raw}", mapping={
            "session_id": session, "processed_position": revision,
            "last_accepted_at": clock_at, "purchased": "0",
        })
        pipe.hset(key, mapping={
            "features": json.dumps({"session_start_event_id": session,
                                    "last_event_id": session, "event_count": 1}),
            "as_of": clock_at, "available_at": clock_at, "feature_revision": revision,
            "run_id": run,
        })
        pipe.rpush(key + ":events", json.dumps(event))
        pipe.rpush(key + ":recent", event["product_id"])
        await pipe.execute()

    model = compat.RecommendationCompatibility("test_feature_mismatch_keeps_personalized_response")
    await model.asyncSetUp()
    model.publish("rec-A", "keep_rules")
    await case.enterAsyncContext(model.registry.serving(120))
    _, _, relations, sample = compat.parity.RecommendationInputParityTests().fixture()
    catalog = {pid: {**row, "as_of": clock_at} for pid, row in sample["catalog"].items()}

    async def neighbors(pool, bundle, ids, request_id):
        return {pid: relations[pid] for pid in ids}

    async def candidates(request, bundle, snapshot, rows):
        snapshot.update(catalog=catalog, purchase_popularity=sample["purchase_popularity"],
                        feature_as_of_at=clock_at)

    case.enterContext(patch.object(compat.api, "read_neighbors_async", neighbors))
    state = case.app.state
    state.request_bundles = model.registry
    state.online_stores = {0: cache}
    state.feature_definition_version = "1"
    state.read_session_inputs = read_session_inputs
    state.interest_item_ids = interest_item_ids
    state.relation_pool = object()
    state.read_candidate_inputs = candidates
    state.rank_recommendations = compat.rank_recommendations
    return {
        "source": "loadtest", "page": "home", "limit": 10,
        "raw_session_id": raw, "user_id": user, "pending": False,
        "last_action_position": {"run_id": run, "partition": 0, "offset": 1},
    }
