"""Read-only pre-publication candidate checks through existing bundle interfaces."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import sha256
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ml.conversion_model.storage import digest, read_json


@contextmanager
def local_evidence():
    """Defer broken local inputs without swallowing publisher read failures."""
    try:
        yield
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise ValueError("Invalid local service evidence JSON") from error


def _current_pointer(publisher):
    # Do not let the validation handler turn an unreadable service pointer into a defer.
    try:
        return publisher.current()
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise RuntimeError("Cannot decode current.json during service validation") from error


def checked_json(artifact):
    if not isinstance(artifact, dict) or set(artifact) != {"path", "sha256"}:
        raise ValueError("Expected an evidence path and SHA-256")
    path = Path(artifact["path"])
    payload = path.read_bytes()
    if sha256(payload).hexdigest() != artifact["sha256"]:
        raise ValueError("Service evidence checksum differs")
    with local_evidence():
        value = json.loads(payload.decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("Expected a service evidence object")
    return value


def api_metadata(settings):
    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    address = settings["model_info_url"]
    parsed = urlsplit(address)
    if (parsed.scheme not in ("http", "https") or not parsed.hostname
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment):
        raise ValueError("Invalid internal model information address")
    headers = {}
    token_env, token_file = settings.get("token_env"), settings.get("token_file")
    if token_env and token_file:
        raise ValueError("Use one existing API authentication source")
    token = os.environ[token_env] if token_env else Path(token_file).read_text(encoding="utf-8").strip() if token_file else None
    if token is not None:
        if not token or not token.isascii() or any(c.isspace() for c in token):
            raise ValueError("Invalid internal model information token")
        headers["Authorization"] = "Bearer " + token
    request = Request(address, headers=headers, method="GET")
    # Match the existing infrastructure reader: never forward a token on redirects.
    with build_opener(NoRedirect()).open(request, timeout=10) as response:
        if response.status != 200:
            raise ValueError("Current service metadata is unavailable")
        return json.load(response)


class ServiceValidation:
    def __init__(self, settings, *, publisher=None, metadata=None, loader=None, relation_status=None):
        self.settings = settings
        self._publisher = publisher
        self._metadata = metadata or (lambda: api_metadata(settings))
        self._loader = loader
        self._relation_status = relation_status
        self.last_result = None

    def publisher(self, context):
        if self._publisher is None:
            from mlops.model_versions import configured_publisher
            return configured_publisher(context["model"])
        return self._publisher

    def runtime(self, context):
        """Read measured runtime evidence, never fill it from the candidate tags."""
        from ml.retraining.steps import utc
        record = checked_json(self.settings["online_evidence"])
        if (record.get("run_id") != context["run_id"] or record.get("model") != context["model"]
                or record.get("current_version") != context["current_version"]
                or record.get("source") != "deployed-input-probe"
                or record.get("status") != "pass"
                or not isinstance(record.get("live_feature_version"), str)
                or not record["live_feature_version"].strip()):
            raise ValueError("Runtime input evidence is missing or belongs to another execution")
        checked = utc(record["checked_at_utc"])
        if checked > datetime.now(timezone.utc):
            raise ValueError("Runtime input evidence is in the future")
        return record

    def live_feature_version(self, context):
        return self.runtime(context)["live_feature_version"]

    def recommendation_request(self, context):
        """Require the real request from this run's verified probe, never a synthetic session."""
        return self.recommendation_probe(context)[0]

    def recommendation_probe(self, context):
        """Read the payload and its expected action from the same verified file."""
        from ml.retraining.recommendation_health import validate_request, web_revision
        record = checked_json(self.settings["probe_inputs"])
        if (context["model"] != "rec_model" or record.get("model") != context["model"]
                or record.get("run_id") != context["run_id"]
                or record.get("feature_version") != self.live_feature_version(context)):
            raise ValueError("Recommendation probe belongs to another run or feature version")
        payload = record.get("post_switch_request")
        validate_request(payload, context.get("replay_run_id"))
        return payload, web_revision(record, payload)

    def model(self, publisher, pointer):
        if self._loader is not None:
            return self._loader(pointer)
        from ml.trial_registry import read_trial
        from mlops.model_versions import relation_ready
        return read_trial(publisher.s3, publisher.bucket, pointer, self._relation_status or relation_ready)

    def probe(self, context, model):
        """Execute supplied candidate inputs; no fitting, version change or comparison tuning."""
        return self.measure(context, model, self.live_feature_version(context))

    def measure(self, context, model, observed_feature):
        """Score a pinned request before issuing a new runtime attestation."""
        import numpy as np
        inputs = checked_json(self.settings["probe_inputs"])
        if (inputs.get("run_id") != context["run_id"] or inputs.get("model") != context["model"]
                or inputs.get("feature_version") != observed_feature
                or not isinstance(inputs.get("rows"), list) or not inputs["rows"]):
            raise ValueError("Candidate probe inputs differ from the run or live feature contract")
        ids = [row["request_id"] for row in inputs["rows"]]
        if any(not isinstance(i, str) or not i for i in ids):
            raise ValueError("Empty probe request IDs")
        if context["model"] == "conversion_model":
            scores = self._purchase_scores(inputs, ids, model)
        elif context["model"] == "rec_model":
            scores = self._recommendation_scores(inputs, ids, model)
        else:
            raise ValueError("Unknown probe model")
        values = np.asarray(scores, dtype="float64")
        if values.shape != (len(ids),) or not np.isfinite(values).all():
            raise ValueError("Candidate reload returned invalid scores")
        return {"requests": len(set(ids)), "scored_rows": len(ids),
                "score_sha256": sha256(values.astype("<f8").tobytes()).hexdigest()}

    @staticmethod
    def _purchase_scores(inputs, ids, model):
        from libs.features.purchase_sequence import FEATURE_NAMES
        if len(set(ids)) != len(ids):
            raise ValueError("Duplicate probe request IDs")
        for row in inputs["rows"]:
            if set(row["inputs"]) != set(FEATURE_NAMES):
                raise ValueError("Expected the six purchase inputs")
        scores = [model.predict(row["inputs"])["purchase_probability"] for row in inputs["rows"]]
        if any(type(s) not in (int, float) or not 0 <= s <= 1 for s in scores):
            raise ValueError("Invalid candidate purchase probability")
        return scores

    @staticmethod
    def _recommendation_scores(inputs, ids, model):
        import numpy as np
        from reco.core import FEATURES
        products = [row["candidate_id"] for row in inputs["rows"]]
        if (any(not isinstance(p, str) or not p for p in products)
                or len(set(zip(ids, products))) != len(ids)):
            raise ValueError("Duplicate or empty recommendation probe candidates")
        if inputs.get("features") != FEATURES:
            raise ValueError("Expected the ordered 18 recommendation inputs")
        matrix = np.asarray([row["inputs"] for row in inputs["rows"]], dtype="float32")
        if matrix.shape != (len(ids), len(FEATURES)) or not np.isfinite(matrix).all():
            raise ValueError("Invalid recommendation candidate input matrix")
        # Match deployed reco.core: a missing price has distance 0 and
        # missing flag 1. Never silently repair a probe or accept NaN inputs
        # that the serving feature calculation cannot produce.
        distance = matrix[:, FEATURES.index("price_distance")]
        missing = matrix[:, FEATURES.index("price_missing")]
        if (not np.isin(missing, (0, 1)).all() or (distance < 0).any()
                or (distance[missing == 1] != 0).any()):
            raise ValueError("Recommendation price inputs differ from the service contract")
        scores = model.predict(matrix, num_threads=1)
        return scores

    def serving_validation_passed(self, context, candidate, registration):
        """Validate before publication. The ML apply task checks the live response after promotion."""
        from mlops.model_versions import feature
        version_field = context["model"] + "_version"
        self.last_result = {"run_id": context["run_id"], "model": context["model"],
                            "candidate_version": candidate, "status": "defer"}
        try:
            self.last_result["stage"] = "runtime_input"
            if not isinstance(registration, dict):
                raise ValueError("Expected the registered candidate result")
            runtime = self.runtime(context)
            publisher = self.publisher(context)
            self.last_result["stage"] = "current_service"
            current = _current_pointer(publisher)
            meta = self._metadata()
            if not isinstance(current, dict) or not isinstance(meta, dict):
                raise ValueError("Expected current pointer and API metadata objects")
            current_hash = current.get("bundle_sha256")
            if (not isinstance(current_hash, str) or len(current_hash) != 64
                    or any(c not in "0123456789abcdef" for c in current_hash)):
                raise ValueError("Current pointer has no valid bundle checksum")
            if (current.get(version_field) != context["current_version"]
                    or meta.get(version_field) != context["current_version"]
                    or meta.get("bundle_sha256") != current_hash):
                raise ValueError("API and current pointer do not describe the expected current version")
            self.last_result["stage"] = "registered_candidate"
            pointer = publisher.verified_candidate(context["run_id"])
            for key in (version_field, "bundle_key", "bundle_sha256", "mlflow_model", "mlflow_version"):
                if (not isinstance(pointer.get(key), str) or not pointer[key]
                        or pointer[key] != registration.get(key)):
                    raise ValueError("Registered candidate and immutable pointer differ")
            if pointer.get(version_field) != candidate or candidate == context["current_version"]:
                raise ValueError("Expected the distinct registered candidate")
            if (context["model"] == "rec_model"
                    and registration.get("retriever_version") != pointer.get("settings", {}).get("retriever_version")):
                raise ValueError("Service check refers to another recommendation relation")
            self.last_result["stage"] = "input_definition"
            live = runtime["live_feature_version"]
            proposed = feature(pointer, context["model"])
            if feature(current, context["model"]) != live:
                raise ValueError("Current pointer differs from the measured input")
            if proposed != live:
                from ml.retraining import feature_trial
                if context["model"] == "rec_model" and feature_trial.isolated_run(context["run_id"]):
                    spec = feature_trial.definition()
                    if (live != spec["base"] or proposed != spec["version"]
                            or publisher.registered != "rec_recommendation_test_279"
                            or pointer["settings"] != registration["settings"]
                            or pointer["mlflow_model"] != publisher.registered):
                        raise ValueError("Unexpected feature trial identity")
                    if (_current_pointer(publisher) != current or self._metadata() != meta
                            or self.runtime(context) != runtime):
                        raise ValueError("Trial baseline changed during verification")
                    self.last_result.update(reason="feature_definition_mismatch",
                        current_version=context["current_version"], live_feature_version=live,
                        candidate_feature_version=proposed, bundle_sha256=pointer["bundle_sha256"])
                    print("ML_SERVICE_CHECK " + json.dumps(self.last_result, sort_keys=True))
                    return False
                raise ValueError("Candidate input definition differs from the deployed input")
            self.last_result["stage"] = "bundle_loading"
            publisher.check_bundle(pointer)
            self.last_result["stage"] = "candidate_prediction"
            observed = self.probe(context, self.model(publisher, pointer))
            self.last_result["stage"] = "current_recheck"
            if (_current_pointer(publisher) != current or self._metadata() != meta
                    or self.runtime(context) != runtime):
                raise ValueError("Current service or runtime input changed during verification")
            self.last_result.update(status="pass", stage="completed", live_feature_version=runtime["live_feature_version"],
                bundle_sha256=pointer["bundle_sha256"], probe=observed,
                checked_at_utc=datetime.now(timezone.utc).isoformat(),
                scope="candidate bundle loading and prediction before publication; not post-switch API health")
        except (KeyError, TypeError, ValueError, OSError) as error:
            self.last_result.update(reason=type(error).__name__)
            print("ML_SERVICE_CHECK " + json.dumps(self.last_result, sort_keys=True))
            return False
        print("ML_SERVICE_CHECK " + json.dumps(self.last_result, sort_keys=True))
        return True


class CheckedRecommendationInputs:
    def __init__(self, source):
        self.source = source
        self.validation = ServiceValidation(source.spec["service_validation"])

    def __getattr__(self, name):
        return getattr(self.source, name)

    def live_feature_version(self, context):
        self.source.bound(context)
        return self.validation.live_feature_version(context)

    def serving_validation_passed(self, context, candidate, registration):
        self.source.bound(context)
        self.source.verify_inputs(context)
        self.validation.recommendation_request(context)
        return self.validation.serving_validation_passed(context, candidate, registration)

    def published_recommendation_passed(self, context, candidate):
        from ml.retraining.recommendation_health import check_published
        self.source.bound(context)
        payload, revision = self.validation.recommendation_probe(context)
        return check_published(context, candidate, payload, expected_revision=revision)


def create_recommendation_inputs(*, manifest=None, output_root=None):
    from ml.retraining.recommendation_inputs import create_inputs
    return CheckedRecommendationInputs(create_inputs(manifest=manifest, output_root=output_root))


def create_conversion_validation(*, manifest=None):
    if manifest is not None:
        from ml.retraining.model_inputs import checked_manifest
        return ServiceValidation(checked_manifest(manifest)["service_validation"])
    path = Path(os.environ["ML_CONVERSION_RUN_SPEC"])
    if digest(path) != os.environ["ML_CONVERSION_SPEC_SHA256"]:
        raise ValueError("Purchase run spec changed before service verification")
    return ServiceValidation(read_json(path)["service_validation"])
