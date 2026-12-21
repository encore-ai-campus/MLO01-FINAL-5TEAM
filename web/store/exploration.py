"""홈 추천의 추첨 결과를 해당 카드의 노출과 클릭에만 연결한다."""
import os
from uuid import uuid4

from django.core import signing


POSITION = 10
_SALT = "store.home.exploration"


def eligible_home(context):
    return (
        context.get("page") == "home" and context.get("raw_session_id")
        and not context.get("popular_only")
        and context.get("replay_status") in ("replaying", "operator_paused")
        and bool(context.get("replay_run_id"))
    )


def request_draw(context):
    return os.environ.get("REC_HOME_EXPLORATION_ENABLED") == "1" and eligible_home(context)


def prepare_card(payload, context):
    items = payload.get("items", [])
    selected = None
    for position, item in enumerate(items, 1):
        if isinstance(item, dict) and item.pop("is_exploration", None) is True and position == POSITION:
            selected = item
    # The flag controls new requests. An older API may already have drawn a
    # card, which still needs its signed proof for both feedback messages.
    if (selected is None or len(items) != POSITION or not eligible_home(context)
            or payload.get("is_fallback") is not False
            or payload.get("recommendation_basis") != "personalized"):
        return
    product_id = str(selected.get("product_id", selected.get("item_id")))
    ranked = [str(value) for value in payload.get("recommendations", [])]
    model = payload.get("rec_model_version")
    if (len(ranked) != POSITION or ranked[-1] != product_id or ranked.count(product_id) != 1
            or not isinstance(model, str) or not model.strip()):
        return
    impression_id = str(uuid4())
    fields = {
        "raw_session_id": context["raw_session_id"], "replay_run_id": context.get("replay_run_id"),
        "request_id": payload["request_id"], "product_id": product_id,
        "impression_id": impression_id, "rec_model_version": model,
    }
    selected.update(is_exploration=True, impression_id=impression_id,
                    exploration_token=signing.dumps(fields, salt=_SALT))


def verified_model_version(payload, kind, run_id):
    """Use the signed impression's model even when a click follows a model swap."""
    try:
        fields = signing.loads(payload["exploration_token"], salt=_SALT, max_age=30 * 24 * 60 * 60)
    except signing.BadSignature:
        return None
    if not run_id or fields["replay_run_id"] != run_id or any(
        fields[key] != payload[key] for key in ("raw_session_id", "request_id", "product_id", "impression_id")
    ):
        return None
    model = fields["rec_model_version"]
    if kind == "impression" and payload.get("rec_model_version") != model:
        return None
    return model
