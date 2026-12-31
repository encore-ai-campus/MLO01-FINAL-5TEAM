"""ML-owned recommendation callbacks for the existing shared Airflow DAG.

Input adapters supply frozen team records. PostgreSQL imports and MLflow registration
reuse existing ML functions; publication, locks and rollback remain infra-owned.
"""

import importlib
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from ml.retraining.cutoff_inputs import validate_publication
from ml.retraining import feature_trial
from ml.retraining.recommendation_stages import (
    COMPARISON_RECOMMENDATION_LIMIT, RecommendationStages, digest_json, file_sha, verified_candidate, write_json,
)
from ml.retraining.steps import recommendation_decision, utc, validate_training_input
from ml.retraining.evaluation_provenance import input_commit


def comparison_policy(publication):
    policy = publication.get("policy")
    limit = policy.get("recommendation_limit") if isinstance(policy, dict) else None
    if type(limit) is not int or limit != COMPARISON_RECOMMENDATION_LIMIT:
        raise ValueError(
            f"Recommendation retraining requires policy.recommendation_limit to be the integer "
            f"{COMPARISON_RECOMMENDATION_LIMIT} for comparison"
        )
    return policy


def pin(path, value):
    """Publish complete immutable evidence, including interrupted/concurrent retries."""
    path = Path(path)
    value = json.loads(json.dumps(value, allow_nan=False))
    with TemporaryDirectory(dir=path.parent, prefix=f".{path.name}.") as directory:
        staged = Path(directory) / path.name
        with staged.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # Same-filesystem link is atomic and refuses an existing destination.
            # rename/replace would overwrite a concurrent winner on POSIX.
            os.link(staged, path)
        except FileExistsError:
            try:
                existing = json.loads(path.read_bytes())
            except (ValueError, UnicodeDecodeError) as error:
                raise ValueError(f"Frozen worker evidence is invalid: {path.name}") from error
            if digest_json(existing) != digest_json(value):
                raise ValueError(f"Frozen worker evidence changed: {path.name}")
    return value


def registration_evidence(root, context, identity, training, relation, *, persist=True):
    """Bind all fitted bundle components before deriving the common MLflow time."""
    from ml.rec_model.relation_provenance import relation_times
    selected = json.loads((root / "selection.json").read_bytes())
    validate_training_input(context, selected)
    binding = {key: context[key] for key in ("run_id", "current_version", "sample_version", "snapshot_id",
                                            "delta_versions", "cutoff_utc")}
    expected = {**binding, "selection_sha256": digest_json(selected),
                "sample_user_list_sha256": selected["sample_user_list_sha256"],
                "code_version": input_commit(context)}
    if any(training.get(key) != value for key, value in expected.items()):
        raise ValueError("Ranker registration evidence differs from the frozen input")
    source = json.loads((root / "relation-source.json").read_bytes())
    manifest, generation = source["manifest"], source["generation"]
    cutoff, relation_end = relation_times(manifest, generation)
    if (cutoff != utc(context["cutoff_utc"])
            or manifest["data_version"] != selected["relation_data_version"]
            or (selected.get("input_manifest_sha256") is not None
                and selected["input_manifest_sha256"] != selected["relation_data_version"])
            or source["checksums"] != {name: manifest["checksums"][name]
                                     for name in ("item_neighbors.csv", "neighbors.json")}):
        raise ValueError("Relation source differs from the frozen input")
    if (training["retriever_version"] != manifest["retriever_version"]
            or relation["retriever_version"] != manifest["retriever_version"]
            or relation["relation_rows"] != generation["support"]["relations"]
            or relation["relation_csv_sha256"] != manifest["checksums"]["item_neighbors.csv"]
            or utc(relation["data_cutoff_at"]) != cutoff
            or utc(relation["train_cutoff_at"]) != relation_end):
        raise ValueError("Relation registration evidence differs from the verified export")
    timing = training["input_timing"]
    split = utc(training["validation_start_utc"])
    raw_key = "last_raw_session_event_for_rankable_groups_utc"
    training_end, validation_end = (utc(timing[key][raw_key]) for key in ("training", "validation"))
    if (training_end != utc(training["train_cutoff_time_utc"])
            or training_end != utc(selected["last_training_event_utc"])
            or not training_end < split <= validation_end < cutoff):
        raise ValueError("Ranker training or early-stopping action time differs from its fitted window")
    for key in ("training", "validation"):
        measured = timing[key]
        if (utc(measured["last_fitted_request_time_utc"]) > utc(measured[raw_key])
                or not measured["last_raw_event_request_id"]):
            raise ValueError("Ranker raw action evidence is incomplete")
    # Registration represents the ranker, its selected iteration and the CF
    # relation together. Held-out comparison requests are not fitted inputs.
    evidence = {"scope": "recommendation-bundle-fitted-inputs", "binding": binding,
                "training_candidate_id": identity, "selection_sha256": digest_json(selected),
                "sample_user_list_sha256": selected["sample_user_list_sha256"],
                "relation_data_version": selected["relation_data_version"],
                "ranker_training_record_sha256": file_sha(root / "candidate/training.json"),
                "ranker_input_timing": timing,
                "relation": {**relation, "source_sha256": digest_json(source)},
                "bundle_last_input_time_utc": max(training_end, validation_end, relation_end).isoformat(),
                "independent_evaluation_included": False}
    return pin(root / "registration-inputs.json", evidence) if persist else evidence


class PolicyInputs:
    def __init__(self, source, policy):
        self.source, self.policy = source, policy

    def __getattr__(self, name):
        return getattr(self.source, name)

    def checked(self, query):
        if query.get("team_input", {}).get("config") != self.policy:
            raise ValueError("Request policy differs from the candidate serving policy")
        return query

    def fit_queries(self, context, selected):
        training, validation, split = self.source.fit_queries(context, selected)
        return ([self.checked(q) for q in training], [self.checked(q) for q in validation], split)

    def stream_fit_queries(self, context, selected):
        from ml.retraining.recommendation_stages import fit_stream
        split_utc, rows = fit_stream(self.source, context, selected)
        return split_utc, ((split, index, self.checked(q)) for split, index, q in rows)

    def evaluation_queries(self, context, old_relation, new_relation):
        for base, trial in self.source.evaluation_queries(context, old_relation, new_relation):
            yield self.checked(base), self.checked(trial)


class RecommendationWorker:
    def __init__(self, inputs, output_root, *, layout="dev", repeats=1000, seed=42, threads=1):
        self.inputs, self.output_root = inputs, Path(output_root)
        if not self.output_root.is_absolute():
            raise ValueError("The worker output root must be an explicit absolute path shared by its tasks")
        self.options = dict(layout=layout, repeats=repeats, seed=seed, threads=threads)

    def directory(self, context):
        run = context.get("run_id")
        if (context.get("model") != "rec_model" or not isinstance(run, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]+", run)):
            raise ValueError("Expected a recommendation request with a valid run_id")
        input_commit(context)
        path = self.output_root / run / "rec_model"
        path.mkdir(parents=True, exist_ok=True)
        pin(path / "request.json", context)
        return path

    def stage(self, context):
        root = self.directory(context)
        publication = json.loads((root / "publication.json").read_bytes())
        return RecommendationStages(root, PolicyInputs(self.inputs, comparison_policy(publication)), **self.options)

    def training_input(self, context):
        root = self.directory(context)
        selected = validate_training_input(context, self.inputs.training_input(context))
        from ml.retraining.recommendation_stages import sample_ids
        sample_ids(self.inputs, context, selected["sample_user_list_sha256"])
        publication = self.inputs.publication(context)
        validate_publication("rec_model", publication, context["current_version"])
        if feature_trial.isolated_run(context["run_id"]):
            if publication["feature_version"] != feature_trial.definition()["version"]:
                raise ValueError("Trial manifest must bind the actual candidate feature calculation")
        comparison_policy(publication)
        pin(root / "publication.json", publication)
        return pin(root / "selection.json", selected)

    def build_relations(self, context, selected):
        root = self.directory(context)
        validate_training_input(context, selected)
        comparison_policy(json.loads((root / "publication.json").read_bytes()))
        pin(root / "selection.json", selected)
        # The adapter calls the existing relation builder; it must reuse the same
        # immutable export on a retry. No data-pipeline source is changed here.
        export = Path(self.inputs.build_relations(context, selected, root / "relations"))
        from ml.rec_model.relation_provenance import read_generation_report, relation_times
        from ml.retraining.retry_policy import load_verified_export
        from ml.trial_registry import verify_relation
        manifest = json.loads((export / "manifest.json").read_bytes())
        generation = read_generation_report(export)
        boundary, _ = relation_times(manifest, generation)
        if (boundary != utc(context["cutoff_utc"]) or not selected.get("relation_data_version")
                or manifest["data_version"] != selected["relation_data_version"]):
            raise ValueError("Relation export differs from the frozen input or cutoff")
        identity = {"manifest": manifest, "generation": generation,
                    "checksums": {name: file_sha(export / name) for name in ("item_neighbors.csv", "neighbors.json")}}
        if any(identity["checksums"][k] != manifest["checksums"][k] for k in identity["checksums"]):
            raise ValueError("Relation export checksum mismatch")
        pin(root / "relation-source.json", identity)
        check = load_verified_export(export)
        relation = verify_relation(manifest, check, generation)
        pin(root / "relation.json", relation)
        return relation["retriever_version"]

    def train(self, context, selected, retriever):
        root = self.directory(context)
        pin(root / "selection.json", selected)
        relation = json.loads((root / "relation.json").read_bytes())
        if relation["retriever_version"] != retriever:
            raise ValueError("Training relation differs from the verified export")
        identity = self.stage(context).train(context, selected, retriever)
        publication = json.loads((root / "publication.json").read_bytes())
        pin(root / "candidate-id.json", {"training_candidate_id": identity, "deploy_version": publication["deploy_version"]})
        return publication["deploy_version"]

    def identity(self, context, candidate):
        root = self.directory(context)
        record = json.loads((root / "candidate-id.json").read_bytes())
        if candidate != record["deploy_version"]:
            raise ValueError("Candidate deployment version differs from this run")
        return root, record["training_candidate_id"]

    def compare(self, context, candidate):
        root, identity = self.identity(context, candidate)
        scored = self.stage(context).compare(context, identity)
        report = {**scored, "training_candidate_id": identity, "candidate_version": candidate}
        return pin(root / "comparison.json", report)

    def registration_inputs(self, context, candidate):
        """Prepare the existing register_trial contract, without external registration."""
        root, identity = self.identity(context, candidate)
        report = self.compare(context, candidate)
        if recommendation_decision(report, context["targets"]) != "candidate":
            raise ValueError("Only an eligible evaluated candidate may be registered")
        from ml.trial_registry import recommendation_contract, training_files, tags_for, check_relation_cutoff
        names, price_policy = recommendation_contract()
        version, training, _ = verified_candidate(root / "candidate", names, {"code_version": input_commit(context)})
        if version != identity:
            raise ValueError("Training artifact identity changed")
        publication = json.loads((root / "publication.json").read_bytes())
        relation = json.loads((root / "relation.json").read_bytes())
        evidence = registration_evidence(root, context, identity, training, relation)
        if feature_trial.isolated_run(context["run_id"]):
            if publication["feature_version"] != training["feature_trial"]["version"]:
                raise ValueError("Trial publication differs from the fitted feature definition")
        policy_bytes = (json.dumps(publication["policy"], ensure_ascii=False, indent=2) + "\n").encode()
        from hashlib import sha256
        model_report = {"features": names, "price_policy": price_policy,
                        "input_code_version": publication["feature_version"],
                        "training_input": {"team_sample": {"version": context["sample_version"]},
                                           "registration_evidence": evidence},
                        "checksums": {"ranker.txt": training["ranker_sha256"], "policy.json": sha256(policy_bytes).hexdigest()}}
        metrics = {metric + "_delta": report["bundle"][metric]["comparison"]["mean_delta"]
                   for metric in ("candidate_recall", "recall", "ndcg")}
        from ml.retraining.frozen_input import source_context
        actual_source = source_context(context)
        receipt = {"deploy_version": candidate, "feature_version": publication["feature_version"],
                   "dataset_version": actual_source["snapshot_id"], "sample_version": context["sample_version"],
                   "train_cutoff_at": evidence["bundle_last_input_time_utc"], "code_version": training["code_version"],
                   "input_tables": (actual_source["source_files"] if actual_source.get("input_format") is not None
                                    else actual_source["delta_versions"]),
                   "model_sha256": training["ranker_sha256"], "metrics": metrics}
        if actual_source.get("input_format") is not None:
            receipt.update(input_format=actual_source["input_format"], quality_receipt=actual_source["quality_receipt"])
        if "feature_trial" in training:
            receipt["feature_trial"] = training["feature_trial"]
        saved_evaluation = self.evaluation_evidence(context, candidate)
        if saved_evaluation is not None:
            model_report["training_input"]["saved_evaluation"] = saved_evaluation
            receipt["evaluation_provenance"] = saved_evaluation
        tags_for("rec_model", receipt)
        # Keep the existing DB/MLflow equality check. The component times and
        # source bindings above must agree before deriving the bundle-level tag.
        check_relation_cutoff(relation, receipt)
        from ml.retraining.ranking_selection import selection_artifacts
        ranking_files = selection_artifacts({**context, "candidate_version": candidate}, report,
            (root / "candidate/ranker.txt").read_bytes(), policy_bytes, relation["retriever_version"])
        bundle = root / "registration"
        if not bundle.exists():
            with TemporaryDirectory(dir=root) as temp:
                staged = Path(temp) / "registration"
                staged.mkdir()
                (staged / "ranker.txt").write_bytes((root / "candidate/ranker.txt").read_bytes())
                (staged / "policy.json").write_bytes(policy_bytes)
                write_json(staged / "price-model.json", model_report)
                write_json(staged / "receipt.json", receipt)
                for name, data in ranking_files.items():
                    (staged / name).write_bytes(data)
                staged.rename(bundle)
        pin(bundle / "price-model.json", model_report)
        pin(bundle / "receipt.json", receipt)
        for name, data in ranking_files.items():
            if not (bundle / name).is_file() or (bundle / name).read_bytes() != data:
                raise ValueError("Frozen ranking selection changed: " + name)
        training_files("rec_model", bundle, receipt, relation)
        return bundle, receipt, relation

    def evaluation_evidence(self, context, candidate):
        """Normal same-image training keeps the existing registration format."""
        return None

    def register_candidate(self, context, candidate):
        # ConfiguredWorker exposes a dispatcher even for file-only adapters.
        if not callable(getattr(self.inputs, "published_recommendation_passed", None)):
            from ml.retraining.retry_policy import MissingRecommendationProbe
            raise MissingRecommendationProbe
        bundle, receipt, relation = self.registration_inputs(context, candidate)
        import boto3
        import mlflow
        from ml.trial_registry import register_trial
        from mlops.model_versions import relation_ready
        uri = os.environ["MLFLOW_TRACKING_URI"]
        mlflow.set_tracking_uri(uri)
        mlflow.set_registry_uri(uri)
        result = register_trial(boto3.client("s3"), os.environ["MODEL_BUCKET"], context["run_id"],
            mlflow.MlflowClient(tracking_uri=uri, registry_uri=uri), os.environ["MLFLOW_EXPERIMENT_ID"],
            "rec_model", bundle, receipt, relation=relation, relation_status=relation_ready, shared=True)
        if result["rec_model_version"] != candidate or result["production_before"] != result["production_after"]:
            raise ValueError("Registration returned another candidate or changed production")
        pin(self.directory(context) / "registration-result.json", result)

    def live_feature_version(self, context):
        self.directory(context)
        value = self.inputs.live_feature_version(context)
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Missing actual online feature definition")
        return value

    def serving_validation_passed(self, context, candidate):
        from ml.retraining.service_validation import local_evidence
        with local_evidence():
            root, identity = self.identity(context, candidate)
            publication = json.loads((root / "publication.json").read_bytes())
            isolated = feature_trial.isolated_run(context["run_id"])
            if not isolated and publication["feature_version"] != self.inputs.live_feature_version(context):
                return False
            result = json.loads((root / "registration-result.json").read_bytes())
        if not isinstance(result, dict) or result.get("rec_model_version") != candidate:
            raise ValueError("Serving validation refers to a different registered candidate")
        if isolated:
            from ml.retraining.service_validation import CheckedRecommendationInputs
            if not isinstance(self.inputs, CheckedRecommendationInputs):
                raise ValueError("Feature trial requires the online validation adapter")
            with local_evidence():
                feature_trial.verify_registration(context, root, identity, result, publication)
                relation = json.loads((root / "relation.json").read_bytes())
            return self.inputs.serving_validation_passed(context, candidate,
                {**result, "retriever_version": relation["retriever_version"]}) is True
        # Use the service pointer, not the offline comparison bundle or the
        # proposed feature definition, as evidence of what is currently active.
        # Infra skips this first-publication check when resuming its own already
        # committed promote/rollback operation.
        from mlops.model_versions import configured_publisher, feature
        current = configured_publisher("rec_model").current()
        if not isinstance(current, dict):
            raise ValueError("Invalid current recommendation pointer")
        current_version = current.get("rec_model_version")
        if current_version is None:
            return False
        if not isinstance(current_version, str) or not current_version.strip():
            raise ValueError("Invalid current recommendation deployment version")
        if current_version != context["current_version"]:
            return False
        if "settings" not in current:
            return False
        if not isinstance(current["settings"], dict):
            raise ValueError("Invalid current recommendation feature settings")
        try:
            current_feature = feature(current, "rec_model")
        except KeyError:
            return False
        if current_feature != publication["feature_version"]:
            return False
        # A file-only preflight cannot confirm the live response after promotion.
        if not callable(getattr(self.inputs, "published_recommendation_passed", None)):
            return False
        with local_evidence():
            relation = json.loads((root / "relation.json").read_bytes())
        return self.inputs.serving_validation_passed(context, candidate,
            {**result, "retriever_version": relation["retriever_version"]}) is True

    def published_recommendation_passed(self, context, candidate):
        self.identity(context, candidate)
        return self.inputs.published_recommendation_passed(context, candidate)


def factory(spec, **kwargs):
    module, sep, name = spec.partition(":")
    if not sep or not module.startswith("ml.") or not name.isidentifier():
        raise ValueError("Expected an ML-owned factory: ml.package.module:function")
    return getattr(importlib.import_module(module), name)(**kwargs)


class ConfiguredWorker:
    """Construct dependencies only inside a task, never while Airflow parses the DAG."""
    METHODS = {"training_input", "build_relations", "train", "compare", "register_candidate",
               "serving_validation_passed", "live_feature_version", "published_recommendation_passed"}

    def __init__(self, input_factory, output_root, conversion_factory=None):
        self.input_factory, self.output_root, self.conversion_factory = input_factory, output_root, conversion_factory
        self.workers = {}

    def build(self, model, manifest, output_root):
        options = {} if manifest is None else {"manifest": manifest, "output_root": output_root}
        if model == "rec_model":
            return RecommendationWorker(factory(self.input_factory, **options), output_root)
        if model == "conversion_model" and self.conversion_factory:
            return factory(self.conversion_factory, **options)
        raise ValueError("A separately configured conversion worker is required for the common purchase path (203)")

    def __getattr__(self, method):
        if method not in self.METHODS:
            raise AttributeError(method)
        def call(context, *args):
            from ml.retraining.cutoff_inputs import checked_pair, per_cutoff, service_manifest, verify_selection
            model = context["model"]
            if per_cutoff(context):
                if method in ("live_feature_version", "serving_validation_passed", "published_recommendation_passed"):
                    worker = self.build(model, service_manifest(context), self.output_root)
                    return getattr(worker, method)(context, *args)
                record = checked_pair(context, targets=context["targets"])
                # Never reuse a legacy environment worker or dispatch to a saved evaluation.
                worker = self.build(model, record["input_manifests"][model], self.output_root)
                if method in ("train", "build_relations"):
                    verify_selection(record, model, args[0])
                result = getattr(worker, method)(context, *args)
                if method == "training_input":
                    verify_selection(record, model, result)
                return result
            if model == 'rec_model':
                registration = (os.environ.get('ML_RECOMMENDATION_REGISTRATION_RESUME_SPEC'),
                                os.environ.get('ML_RECOMMENDATION_REGISTRATION_RESUME_SHA256'))
                if any(registration):
                    if not all(registration):
                        raise ValueError('Saved registration requires both spec path and SHA-256')
                    from ml.retraining.saved_registration import configured_call
                    return configured_call(method, context, args, self.input_factory, self.output_root, *registration)
            if method == 'compare' and model == 'rec_model':
                configured = (os.environ.get('ML_RECOMMENDATION_EVALUATION_RESUME_SPEC'),
                              os.environ.get('ML_RECOMMENDATION_EVALUATION_RESUME_SHA256'))
                if any(configured):
                    if not all(configured):
                        raise ValueError('Saved evaluation requires both spec path and SHA-256')
                    from ml.retraining.saved_evaluation import configured_compare
                    return configured_compare(context, *args)
            if model not in self.workers:
                self.workers[model] = self.build(model, None, self.output_root)
            return getattr(self.workers[model], method)(context, *args)
        return call


def create_worker():
    return ConfiguredWorker(os.environ["ML_RECOMMENDATION_INPUT_FACTORY"],
                            os.environ["ML_RETRAINING_OUTPUT_ROOT"], os.environ.get("ML_CONVERSION_WORKER_FACTORY"))
