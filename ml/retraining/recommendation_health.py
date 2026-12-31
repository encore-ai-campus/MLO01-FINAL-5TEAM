"""Validate the published bundle and an actual recommendation on one direct API connection."""

from hashlib import sha256
import json
import os
from http.client import HTTPConnection, HTTPSConnection
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from ml.retraining.ranking_selection import SELECTION_FILES, validate_selection_artifacts


def validate_request(payload, replay):
    """Reject missing sessions and unrelated clocks before switching."""
    from ml.retraining.steps import utc
    if not isinstance(payload, dict) or payload.get("popular_only", False) is not False:
        raise ValueError("A real recommendation request is required")
    source = payload.get("source", "web")
    page = payload.get("page")
    replay_view = source == "replay" and page == "detail"
    if ((page not in ("home", "list") and not replay_view) or payload.get("pending") is not False
            or payload.get("request_purpose") is not None or payload.get("clock_failure_reason") is not None):
        raise ValueError("Expected a ready personalized request or the replay generator's view request")
    if replay_view:
        # The replay generator posts a detail context to /internal/recommendations.
        # /internal/recommendations/detail is a separate web-only relation endpoint.
        product = payload.get("current_product_id")
        if type(product) is not int or not 0 < product < 2**63:
            raise ValueError("Missing product for the replay view")
    limit = payload.get("limit", 10)
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("Invalid recommendation limit")
    status = payload.get("replay_status")
    run = payload.get("replay_run_id")
    if status in ("replaying", "operator_paused"):
        if not isinstance(run, str) or not run.strip() or run != replay:
            raise ValueError("Wrong replay in recommendation request")
        utc(payload["replay_at"])
    elif status != "no_replay" or run is not None or source != "web":
        raise ValueError("Invalid recommendation clock")
    if source == "web":
        key = payload.get("raw_session_id")
        if not isinstance(key, str) or not key.strip() or len(key) > 256:
            raise ValueError("Missing recommendation session")
    elif source == "replay":
        user = payload.get("user_id")
        if not isinstance(user, str) or len(user) > 256 or not user.isascii() or not user.isdecimal():
            raise ValueError("Missing replay user")
    else:
        raise ValueError("Unsupported recommendation source")
    position = payload.get("last_action_position")
    if source == "web" or replay_view or position is not None:
        if (not isinstance(position, dict) or "run_id" not in position or position["run_id"] != run
                or any(type(position.get(k)) is not int or not 0 <= position[k] < limit
                       for k, limit in (("partition", 2**31), ("offset", 2**63)))):
            raise ValueError("Invalid last action position")


def web_revision(record, payload):
    """Bind measured web probes to the accepted action, not a later processing checkpoint."""
    if payload.get("source", "web") != "web" or payload["replay_status"] != "no_replay":
        return None
    if not {"source_feature_revision", "source_request_sha256", "source_response_sha256"}.intersection(record):
        return None
    revision = record.get("source_feature_revision")
    parts = revision.rsplit(":", 2) if isinstance(revision, str) else []
    if len(parts) != 3 or not parts[0].strip():
        raise ValueError("Missing web feature revision")
    writer, partition, offset = parts
    position = payload["last_action_position"]
    if (partition != str(position["partition"]) or not offset.isascii() or not offset.isdecimal()
            or len(offset) > 19 or int(offset) > position["offset"]):
        raise ValueError("Web feature revision does not match the request checkpoint")
    return writer, revision


def _same_web_action(response, expected):
    return expected is None or (response.get("screen_writer_run_id"), response.get("feature_revision")) == expected


def observe(payload):
    """Do not follow redirects or reconnect between metadata reads and the recommendation."""
    base = urlsplit(os.environ["MODEL_VERSION_API"].rstrip("/"))
    if (base.scheme not in ("http", "https") or not base.hostname or base.username is not None
            or base.password is not None or base.query or base.fragment):
        raise ValueError("Invalid configured API endpoint")
    token = Path(os.environ.get("MODEL_VERSION_TOKEN_FILE", "/run/secrets/recommendation_token")).read_text(
        encoding="utf-8").strip()
    if not token or not token.isascii() or any(c.isspace() for c in token):
        raise ValueError("Invalid model version credential")
    connection = (HTTPSConnection if base.scheme == "https" else HTTPConnection)(base.hostname, base.port, timeout=5)
    request_id = str(uuid4())
    headers = {"Authorization": "Bearer " + token, "Accept": "application/json"}
    metadata = base.path + "/internal/model-version/rec_model"

    def read(method, path, body=None):
        extra = {"X-Request-ID": request_id, "Content-Type": "application/json"} if body is not None else {}
        connection.request(method, path, body, {**headers, **extra})
        result = connection.getresponse()
        raw = result.read()
        if result.status != 200 or result.getheader("Location") is not None:
            raise ValueError("Recommendation check did not receive a successful response")
        return result, json.loads(raw)

    try:
        connection.connect()
        connection.auto_open = False
        _, before = read("GET", metadata)
        reply, response = read("POST", base.path + "/internal/recommendations", json.dumps(payload).encode())
        _, after = read("GET", metadata)
        return dict(metadata_before=before, metadata_after=after, request_id=request_id,
                    response_request_id=reply.getheader("X-Request-ID"), http_status=reply.status, response=response)
    finally:
        connection.close()


def check_published(context, candidate, payload, *, expected_revision=None):
    from ml.conversion_model.models.logistic.bundle_registry import object_bytes
    from mlops.model_versions import configured_publisher
    publisher = configured_publisher("rec_model")
    pointer = publisher.current()
    intent = pointer.get("publication", {}).get("intent", {})
    if (intent.get("action") != "promote" or intent.get("run_id") != context["run_id"]
            or intent.get("trial_id") != context["run_id"] or intent.get("target_version") != candidate
            or pointer.get("rec_model_version") != candidate
            or publisher.verified_candidate(context["run_id"]) != {
                k: v for k, v in pointer.items() if k != "publication"}):
        return False
    key = pointer["bundle_key"]
    manifest = object_bytes(publisher.s3, publisher.bucket, key)[0]
    prefix = key.rsplit("/", 1)[0]
    files = {name: object_bytes(publisher.s3, publisher.bucket, f"{prefix}/{name}")[0]
             for name in SELECTION_FILES | {"ranker.txt", "policy.json"}}
    observation = observe(payload)
    passed = normal_recommendation_passed(candidate=candidate, pointer=pointer, manifest=manifest,
                                          files=files, **observation)
    basis = "ranked" if payload.get("source") == "replay" else "personalized"
    response = observation["response"]
    passed = (passed and response["recommendation_basis"] == basis
              and len(response["recommendations"]) <= payload.get("limit", 10)
              and _same_web_action(response, expected_revision)
              and publisher.current() == pointer)
    print("ML_SERVICE_CHECK " + json.dumps({
        "stage": "post_switch_recommendation", "status": "pass" if passed else "failed",
        "run_id": context["run_id"], "candidate_version": candidate,
        "bundle_sha256": sha256(manifest).hexdigest(), "request_id": observation["request_id"],
        "is_fallback": (response["is_fallback"] if isinstance(response, dict)
                        and type(response.get("is_fallback")) is bool else None),
        "ranking_mode": response["ranking_mode"] if passed else None,
        "returned": len(response["recommendations"]) if passed else None,
    }, sort_keys=True))
    return passed


def _product_id(value):
    return (isinstance(value, str) and value.isascii() and value.isdecimal()
            and not value.startswith("0"))


def _visible_personal_item(item):
    """Match the home/list personal shelf in web/static/screen_recommendations.js."""
    sources = item.get("personalization_sources")
    if not isinstance(sources, list) or len(item["item_id"]) > 19:
        return False
    if "session_interest" in sources or "prior_visit_interest" in sources:
        return True
    related = item.get("related_product_ids")
    return ("cf" in sources and isinstance(related, list)
            and any(_product_id(seed) and len(seed) <= 19 for seed in related))


def normal_recommendation_passed(*, candidate, pointer, manifest, files, metadata_before,
                                 metadata_after, request_id, response_request_id, http_status, response):
    """Check one API process. Supply its model metadata immediately before and after the request.

    The publisher verifies ownership, registry and relation readiness. The API returns its bundle
    digest on the metadata endpoint and its actual ranking on the recommendation endpoint.
    """
    if (not isinstance(candidate, str) or not candidate.strip()
            or not isinstance(request_id, str) or not request_id.strip()
            or not isinstance(manifest, bytes) or not isinstance(files, dict)
            or not all(isinstance(value, dict) for value in (pointer, metadata_before, metadata_after, response))
            or http_status != 200 or response_request_id != request_id or response.get("request_id") != request_id
            or response.get("status") != "ok" or response.get("is_fallback") is not False
            or response.get("fallback_reason") is not None
            or response.get("recommendation_basis") not in ("personalized", "ranked")):
        return False
    digest = sha256(manifest).hexdigest()
    for record in (pointer, metadata_before, metadata_after):
        if (record.get("rec_model_version") != candidate or record.get("bundle_sha256") != digest
                or ("is_fallback" in record and record["is_fallback"] is not False)):
            return False
    if (response.get("rec_model_version") != candidate
            or ("bundle_sha256" in response and response["bundle_sha256"] != digest)):
        return False

    try:
        bundle = json.loads(manifest)
        settings = bundle["settings"]
        relation = settings["retriever_version"]
        if (pointer["settings"] != settings or bundle["relation"]["retriever_version"] != relation
                or response["retriever_version"] != relation):
            return False
        for name in SELECTION_FILES | {"ranker.txt", "policy.json"}:
            if sha256(files[name]).hexdigest() != bundle["checksums"][name]:
                return False
        choice = validate_selection_artifacts(files, relation)
        ranker = settings["ranker_version"] if choice["mode"] == "hybrid" else None
        if (choice["rec_model_version"] != candidate or choice["model_sha256"] != settings["ranker_version"]
                or choice["policy_sha256"] != settings["policy_version"]
                or response["ranking_mode"] != choice["ranking_mode"] or response["ranker_version"] != ranker):
            return False
    except (KeyError, TypeError, ValueError, AttributeError):
        return False

    products = response.get("recommendations")
    count = response.get("candidate_count")
    if not (isinstance(products, list) and 1 <= len(products) <= 10
            and type(count) is int and len(products) <= count <= 100
            and all(_product_id(product) for product in products)
            and len(set(products)) == len(products)):
        return False
    personalized = response["recommendation_basis"] == "personalized"
    if "items" not in response:
        return not personalized
    items = response["items"]
    return (isinstance(items, list) and len(items) == len(products)
            and all(isinstance(item, dict) and item.get("item_id") == product
                    and (not personalized or item.get("product_id") in (None, product))
                    and type(item.get("rank")) is int and item["rank"] == rank
                    for rank, (item, product) in enumerate(zip(items, products), 1))
            and (not personalized or any(_visible_personal_item(item) for item in items)))
