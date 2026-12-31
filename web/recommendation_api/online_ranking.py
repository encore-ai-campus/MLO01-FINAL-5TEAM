"""Score a DE session snapshot with the model and relation version pinned for its request."""

import json
import logging
import math
import os
from datetime import datetime
from hashlib import sha256
from threading import local
from types import MappingProxyType

from serving_tasks import FallbackReason, PersonalizationSkipped
from ranking_input_version import runtime_input_code_version


logger = logging.getLogger('uvicorn.error')


class RankingAssets:
    """Keep one native LightGBM predictor per ranking thread and per model bundle."""

    def __init__(self, model_text, policy, selection, *, model_sha256, policy_sha256):
        self._model_text = model_text
        self._predictors = local()
        self.policy = MappingProxyType(policy)
        self.selection = MappingProxyType(selection)
        self.model_sha256 = model_sha256
        self.policy_sha256 = policy_sha256

    def predictor(self):
        from lightgbm import Booster

        model = getattr(self._predictors, "model", None)
        if model is None:
            model = Booster(model_str=self._model_text)
            self._predictors.model = model
        return model


def _reject_selection(reason, version, detail):
    logger.warning(
        "ranking_selection_rejected reason=%s rec_model_version=%s detail=%s",
        reason,
        getattr(version, "rec_model_version", None),
        detail,
    )


def _selection_read_reason(exc):
    if isinstance(exc, OSError):
        return "selection_file_unreadable"
    if isinstance(exc, json.JSONDecodeError):
        return "selection_json_invalid"
    message = str(exc)
    if message == "Selection checksum differs":
        return "selection_checksum_mismatch"
    if message == "Expected a SHA-256 checksum":
        return "invalid_selection_sha256"
    return "selection_file_invalid"


def _selection_mode_reason(exc):
    message = str(exc)
    if message == "Selection model_sha256 differs":
        return "selection_model_mismatch"
    if message == "Selection policy_sha256 differs":
        return "selection_policy_mismatch"
    if message == "Selection relation differs":
        return "selection_relation_mismatch"
    return "selection_incompatible"


def _validate_bundle_contract(components, version):
    from ml.rec_model.inference import validate_serving_limits
    from ml.rec_model.price_policy import PRICE_POLICY, prior_visit_limit
    from reco.core import FEATURES

    model_data = components["ranker.txt"]
    policy_data = components["policy.json"]
    schema = json.loads(components["feature_schema.json"])
    if (len(FEATURES) != 18 or schema["features"] != FEATURES
            or schema["dtype"] != "float32" or schema["price_policy"] != PRICE_POLICY):
        raise ValueError("Unsupported recommendation feature schema")
    if version is not None and (
        version.feature_schema_version != schema["input_code_version"]
        or version.ranker_version != sha256(model_data).hexdigest()
        or version.policy_version != sha256(policy_data).hexdigest()
    ):
        raise ValueError("Recommendation components do not match the pinned versions")

    if schema["input_code_version"] != runtime_input_code_version():
        raise ValueError("Recommendation input version differs from the packaged calculation code")

    policy = json.loads(policy_data)
    validate_serving_limits(policy)
    prior_visit_limit(policy)
    if policy.get("demo_ranking_mode") != "protected_interest_then_lightgbm":
        raise ValueError("The recommendation policy does not select the deployed LightGBM mode")
    weights = policy["request_weights"]
    if (not isinstance(weights, list) or len(weights) != 3
            or any(type(w) not in (int, float) or not math.isfinite(w) for w in weights)):
        raise ValueError("Invalid recommendation action weights")
    for field in ("history_items", "direct_items", "neighbors_per_item"):
        if type(policy[field]) is not int or policy[field] < 0:
            raise ValueError(f"Invalid recommendation policy field {field}")
    half_life = policy["half_life_hours"]
    if type(half_life) not in (int, float) or not math.isfinite(half_life) or half_life <= 0:
        raise ValueError("Invalid recommendation interest half-life")
    return model_data, policy_data, policy, FEATURES


def prepare_ranking_assets(components, *, version=None):
    """Validate the same ordered feature and price contract used by ML's registry."""
    from ml.rec_model.serving_selection import read_selection, read_selection_bytes, selected_mode

    try:
        model_data, policy_data, policy, features = _validate_bundle_contract(components, version)
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        logger.warning(
            "ranking_bundle_rejected rec_model_version=%s detail=%s",
            getattr(version, "rec_model_version", None),
            exc,
        )
        raise

    if version is None:
        _reject_selection("missing_pinned_bundle_version", version, "pinned bundle version is required")
        raise ValueError('A reviewed ranking selection file, checksum and pinned bundle are required')

    if "serving-selection.json" in components:
        selection_source = "bundle"
        try:
            selection_data = components["serving-selection.json"]
            selection_sha256 = sha256(selection_data).hexdigest()
            selection = read_selection_bytes(selection_data, selection_sha256)
            if selection.get("rec_model_version") != version.rec_model_version:
                raise ValueError('Selection deployment version differs')
            comparison = components["ranking-comparison.json"]
            if selection["comparison_sha256"] != sha256(comparison).hexdigest():
                raise ValueError('Selection comparison checksum differs')
        except (KeyError, TypeError, ValueError) as exc:
            _reject_selection("selection_bundle_invalid", version, exc)
            raise ValueError('Invalid bundled ranking selection') from exc
    else:
        selection_source = "legacy_bootstrap"
        selection_path = os.getenv('REC_RANKING_SELECTION_FILE', '').strip()
        selection_sha256 = os.getenv('REC_RANKING_SELECTION_SHA256', '').strip()
        if not selection_path and not selection_sha256:
            _reject_selection(
                "missing_selection_config",
                version,
                "REC_RANKING_SELECTION_FILE and REC_RANKING_SELECTION_SHA256 are empty",
            )
            raise ValueError('A reviewed ranking selection file, checksum and pinned bundle are required')
        if not selection_path:
            _reject_selection("missing_selection_file_config", version, "REC_RANKING_SELECTION_FILE is empty")
            raise ValueError('A reviewed ranking selection file, checksum and pinned bundle are required')
        if not selection_sha256:
            _reject_selection("missing_selection_sha256_config", version, "REC_RANKING_SELECTION_SHA256 is empty")
            raise ValueError('A reviewed ranking selection file, checksum and pinned bundle are required')
        legacy_version = os.getenv('REC_LEGACY_SELECTION_MODEL_VERSION', '').strip()
        if not legacy_version or version.rec_model_version != legacy_version:
            _reject_selection("legacy_selection_version_mismatch", version,
                              "A bundled selection is required outside the explicit legacy model version")
            raise ValueError('A bundled selection is required outside the explicit legacy model version')

        try:
            selection = read_selection(selection_path, selection_sha256)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            _reject_selection(_selection_read_reason(exc), version, exc)
            raise

    model_sha256 = sha256(model_data).hexdigest()
    policy_sha256 = sha256(policy_data).hexdigest()
    try:
        selected_mode(selection, policy, model_sha256=model_sha256,
                      policy_sha256=policy_sha256, retriever_version=version.retriever_version)
    except ValueError as exc:
        _reject_selection(_selection_mode_reason(exc), version, exc)
        raise

    assets = RankingAssets(model_data.decode("utf-8"), policy, selection,
                           model_sha256=model_sha256, policy_sha256=policy_sha256)
    if assets.predictor().feature_name() != features:
        logger.warning(
            "ranking_bundle_rejected rec_model_version=%s detail=%s",
            version.rec_model_version,
            "LightGBM feature order differs from the published schema",
        )
        raise ValueError("LightGBM feature order differs from the published schema")
    logger.info('ranking_selection_loaded decision=%s selection_sha256=%s rec_model_version=%s source=%s',
                selection['decision'], selection_sha256, version.rec_model_version, selection_source)
    return assets


def _seconds(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("An online feature timestamp must include its timezone")
    return int(value.timestamp())


def _product_id(value):
    if type(value) is str and value.isascii() and value.isdecimal():
        value = int(value)
    if type(value) is not int or value < 1:
        raise ValueError("Invalid online product ID")
    return value


def _state(policy, snapshot, read_at):
    from ml.rec_model.price_policy import PriceState

    state = PriceState(policy)
    # Products in a single catalog read often share a publication timestamp.
    previous = object()
    for product, row in snapshot["catalog"].items():
        observed = row["as_of"]
        if observed is not previous and not (type(observed) is str and observed == previous):
            if _seconds(observed) > read_at:
                raise ValueError("Catalog observation follows the feature read")
            previous = observed
        price = None if row["price"] is None else float(row["price"])
        if price is not None and not math.isfinite(price):
            raise ValueError("Invalid catalog price")
        # The published price policy treats zero as unobserved.
        state.metadata[_product_id(product)] = {
            "category": row["category"] or "", "brand": row["brand"] or "",
            "price": price if price != 0 else None,
        }
    for product, count in snapshot["purchase_popularity"].items():
        product = _product_id(product)
        if type(count) is not int or count < 0:
            raise ValueError("Invalid seven-day distinct buyer count")
        if count and product in state.metadata:
            state.popularity[product] = count
    return state


def _events(snapshot, state, read_at):
    from reco.core import Event

    events = []
    rows = snapshot["current_events"]
    for order, row in enumerate(rows):
        session_id = row["session_start_event_id"]
        if session_id != snapshot["session_id"]:
            raise ValueError("Session history contains a different session")
        product = _product_id(row["product_id"])
        metadata = state.metadata[product]
        timestamp = row["ts"] if "ts" in row else _seconds(row["event_time"])
        if timestamp > read_at:
            raise ValueError("Session event follows the feature read")
        action = row["action"] if "action" in row else {"view": 0, "cart": 1, "purchase": 2}[row["event_type"]]
        events.append(Event(
            event_id=row["event_id"], ts=timestamp, row_no=row["event_seq"], source=row["source"],
            user=row.get("user_id"), item=product, action=action,
            category=metadata["category"], brand=metadata["brand"], price=metadata["price"],
            raw_session=snapshot["raw_session_id"], session=session_id, order=order,
        ))
    if not events:
        raise ValueError("The current session has no accepted action")
    return events


class _RelationRows:
    def __init__(self, version, rows):
        self.version = version
        self.rows = rows

    def get_many(self, products):
        # The SQL phase supplies all seeds, including an empty list for a seed with no neighbors.
        return {product: self.rows[product] for product in products}


def _supplements(snapshot, at):
    windows = snapshot.get('home_product_windows')
    if not windows or snapshot['page'] != 'home' or snapshot.get('exploration_counts') is None:
        return None
    from home_exploration import select_product_pool
    return select_product_pool(windows, snapshot['replay_run_id'], min(at, _seconds(snapshot['replay_at'])))


def _response_item(item, catalog):
    product = _product_id(item["item_id"])
    metadata = catalog.get(product)
    if metadata is None:
        if (item.get('rank') != 10 or item.get('is_exploration') is not True
                or item.get('personalization_sources') != ['product_metadata']):
            raise ValueError('Missing ranking metadata')
        metadata = item
    return {**item, "item_id": str(product),
            "related_product_ids": [str(pid) for pid in item.get('related_product_ids', ())],
            "brand": metadata["brand"], "category": metadata["category"], "price": metadata["price"]}


def rank_recommendations(bundle, snapshot, rows):
    from lightgbm.basic import LightGBMError
    from ml.rec_model.candidates.team_prior_interest import PriorSessionItem, TeamPriorInterest
    from ml.rec_model.serving_selection import rank_selected_team_request, selected_mode

    try:
        read_at = _seconds(snapshot["feature_read_at"])
        state = _state(bundle.assets.policy, snapshot, read_at)
        events = _events(snapshot, state, read_at)
        event = events[-1]
        if snapshot["page"] == "detail" and (
            event.action != 0 or _product_id(snapshot["current_product_id"]) != event.item
        ):
            raise PersonalizationSkipped(FallbackReason.DETAIL_CONTEXT_MISMATCH)
        aggregate = snapshot.get("team_prior_interest")
        if aggregate is None or not isinstance(aggregate, TeamPriorInterest):
            prior = {
                _product_id(row["product_id"]): PriorSessionItem(
                    row["views"], row["carted"], _seconds(row["event_time_utc"])
                )
                for row in snapshot["prior_interest"]
            }
            aggregate = TeamPriorInterest(event.event_id, event.user, event.session, read_at, prior)
        selection = dict(bundle.assets.selection)
        mode = selected_mode(selection, bundle.assets.policy,
                             model_sha256=bundle.assets.model_sha256,
                             policy_sha256=bundle.assets.policy_sha256,
                             retriever_version=bundle.version.retriever_version)
        predictor = bundle.assets.predictor() if mode == 'hybrid' else None
        output = rank_selected_team_request(
            selection,
            state, event, _RelationRows(bundle.version.retriever_version, rows),
            model_sha256=bundle.assets.model_sha256, policy_sha256=bundle.assets.policy_sha256,
            rec_model_version=bundle.version.rec_model_version,
            ranker_version=bundle.version.ranker_version, booster=predictor,
            personalized_only=bool(snapshot.get('screen_related_only')),
            home_new_products=_supplements(snapshot, read_at),
            home_exploration_counts=snapshot.get('exploration_counts') if snapshot['page'] == 'home' else None,
            current_events=events, prior_interest=aggregate, feature_read_at=read_at,
            user_purchases=snapshot["user_purchases"], browser_purchases=snapshot["browser_purchases"],
        )
        items = [_response_item(item, state.metadata) for item in output["items"]]
        today_interest = snapshot.get("today_interest")
        interest_day_revisions = (
            today_interest.get("revisions")
            if isinstance(today_interest, dict) and today_interest.get("revisions")
            else None
        )
        recent_interest = snapshot.get("recent_interest")
        interest7d_as_of_at = recent_interest.get("as_of") if isinstance(recent_interest, dict) else None
        return {
            **output, "items": items, "recommendations": [item["item_id"] for item in items],
            "feature_revision": snapshot["feature_revision"], "feature_as_of_at": snapshot["feature_as_of_at"],
            "feature_read_at": snapshot["feature_read_at"],
            "interest_day_revisions": interest_day_revisions,
            "interest7d_as_of_at": interest7d_as_of_at,
            "occurred_at": snapshot["current_events"][-1]["event_time"],
            "session": {"as_of": snapshot["as_of"], "available_at": snapshot["available_at"]},
        }
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise PersonalizationSkipped(FallbackReason.RANKING_INPUTS_UNAVAILABLE) from exc
    except LightGBMError as exc:
        raise PersonalizationSkipped(FallbackReason.RANKING_UNAVAILABLE) from exc
