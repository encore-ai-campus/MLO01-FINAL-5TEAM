"""Purchase ML callbacks; reuse frozen-truth checks, fitting, evaluation and trial registration.

Publication, shared locks and rollback belong to the existing infrastructure worker.
"""

import json
import os
import re
from pathlib import Path

from ml.conversion_model.storage import digest, read_json, staging_directory
from ml.retraining import conversion_trial as trial
from ml.retraining.cutoff_inputs import MODE, validate_publication
from ml.retraining.recommendation_worker import digest_json, factory, pin
from ml.retraining.steps import conversion_run_decision, run_inputs, training_commit


class ConversionWorker:
    def __init__(self, spec, snapshot, samples, output_root, *, spec_sha256, team_labels=None,
                 confirmations=None, visit_close_basis="first_closed_second", validation=None):
        self.spec_path, self.snapshot, self.samples = map(Path, (spec, snapshot, samples))
        self.output_root = Path(output_root)
        self.team_labels = Path(team_labels) if team_labels else None
        self.confirmations = Path(confirmations) if confirmations else None
        self.spec_sha256, self.visit_close_basis, self.validation = spec_sha256, visit_close_basis, validation
        if not self.output_root.is_absolute():
            raise ValueError("The shared worker output root must be absolute")
        if not isinstance(spec_sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", spec_sha256):
            raise ValueError("Expected the frozen conversion run spec SHA-256")

    def directory(self, context):
        if context.get("model") != "conversion_model" or not isinstance(context.get("run_id"), str) or not re.fullmatch(
                r"[A-Za-z0-9_-]+", context["run_id"]):
            raise ValueError("Expected a valid conversion run_id")
        frozen = {**context, "code_version": training_commit(context)}
        root = self.output_root / context["run_id"] / "conversion_model"
        root.mkdir(parents=True, exist_ok=True)
        pin(root / "request.json", frozen)
        return root, frozen

    def prepared(self, context):
        root, frozen = self.directory(context)
        if digest(self.spec_path) != self.spec_sha256:
            raise ValueError("Frozen conversion run spec changed")
        spec = read_json(self.spec_path)
        if "ml_input_binding" in frozen:
            from ml.retraining.model_inputs import verify_model_context
            binding = verify_model_context(frozen, expected_manifest={
                "path": str(self.spec_path.resolve()), "sha256": self.spec_sha256})
            runtime_spec = {**spec, "request": {k: v for k, v in frozen.items() if k != "targets"},
                            "quality_audit": binding["common_audit"]}
        else:
            from ml.retraining.cutoff_inputs import ENVELOPE, per_cutoff
            expected = run_inputs(spec["request"], spec["quality_audit"], frozen["targets"])
            expected["code_version"] = training_commit(expected)
            source_request = {k: v for k, v in frozen.items() if k not in ENVELOPE} if per_cutoff(frozen) else frozen
            if expected != source_request:
                raise ValueError("Conversion spec differs from the common DAG context")
            runtime_spec = spec
        from ml.retraining.frozen_input import source_context
        actual_context = source_context(frozen)
        if not actual_context.get("replay_run_id"):
            raise ValueError("The purchase worker requires the team prediction-truth replay run")
        if self.team_labels is None and 'official_preparation' not in spec:
            raise ValueError('The replay purchase worker requires its team prediction-truth file')
        source = {"spec_sha256": self.spec_sha256, "labels_sha256": digest(self.team_labels) if self.team_labels else None,
                  "confirmations_sha256": digest(self.confirmations) if self.confirmations else None,
                  "visit_close_basis": self.visit_close_basis}
        pin(root / "input-files.json", source)
        prepared = trial.prepare(runtime_spec, self.snapshot, self.samples, frozen["targets"], team_labels=self.team_labels,
                                 confirmations=self.confirmations, visit_close_basis=self.visit_close_basis)
        prepared.context = frozen
        fixed, hashes = trial.baseline_models(spec)
        if "worker_inputs" in spec:
            trial.check_comparison_inputs(fixed, prepared.evaluation)
        publication = spec["publication"]
        validate_publication("conversion_model", publication, frozen["current_version"])
        if publication["feature_version"] != prepared.source.input_version:
            raise ValueError("Expected a distinct conversion deploy version with the actual input definition")
        pin(root / "publication.json", publication)
        pin(root / "baseline.json", hashes)
        selected = {**prepared.evidence, "sample_user_list_sha256": prepared.sample.identity()["user_list_sha256"],
                    "snapshot_sha256": prepared.fingerprints, **source, "code_version": frozen["code_version"]}
        if frozen.get("input_mode") == MODE:
            labels = {}
            for row in prepared.evaluation:
                if labels.setdefault(row["visit_id"], row["label"]) != row["label"]:
                    raise ValueError("Conflicting evaluation labels for one session")
            purchases = sum(labels.values())
            selected["evaluation_counts"] = {"purchase_visits": purchases,
                                             "nonpurchase_visits": len(labels) - purchases}
        pin(root / "selection.json", selected)
        summary = trial.input_summary(prepared)
        summary.update(worker_quality_gate_checked=True, ready_for_worker=True,
                       check_scope="ml_worker_input_only")
        pin(root / "input-check.json", summary)
        return root, prepared, selected, fixed

    def training_input(self, context):
        # No fit or score call occurs here; this is the same preflight as --check-inputs.
        return self.prepared(context)[2]

    def train(self, context, selected, retriever):
        root, prepared, actual, _ = self.prepared(context)
        if retriever is not None or selected != actual:
            raise ValueError("Purchase training selection differs from the prepared input")
        publication = read_json(root / "publication.json")
        folder = root / "candidate"
        if not folder.exists():
            with staging_directory(root) as temp:
                staged = temp / "candidate"
                trial.train_candidate(prepared, staged)
                trial.baseline_models(prepared.spec)
                pin(staged / "files.json", {name: digest(staged/name) for name in ("logistic.json", "report.json")})
                staged.rename(folder)
        self.identity(context, publication["deploy_version"])
        return publication["deploy_version"]

    def identity(self, context, candidate):
        root, frozen = self.directory(context)
        publication = read_json(root / "publication.json")
        if candidate != publication["deploy_version"]:
            raise ValueError("Candidate differs from this run")
        folder = root / "candidate"
        hashes = read_json(folder / "files.json")
        if hashes != {name: digest(folder/name) for name in ("logistic.json", "report.json")}:
            raise ValueError("Candidate files changed")
        report = read_json(folder / "report.json")
        selected = read_json(root / "selection.json")
        if (report.get("training_code", {}).get("git_commit") != frozen["code_version"]
                or report["snapshot_sha256"] != selected["snapshot_sha256"]
                or report["sample"]["version"] != frozen["sample_version"]
                or report["sample"]["user_list_sha256"] != selected["sample_user_list_sha256"]
                or report["training_input"] != {k: selected[k] for k in report["training_input"]}
                or report["models"]["logistic"]["sha256"] != hashes["logistic.json"]):
            raise ValueError("Candidate training evidence differs from the frozen run")
        return root, report

    def compare(self, context, candidate):
        root, prepared, _, fixed = self.prepared(context)
        self.identity(context, candidate)
        comparison_inputs = {'evaluation_rows_sha256': trial.rows_hash(prepared.evaluation),
                             'candidate_model_sha256': digest(root / 'candidate/logistic.json')}
        path = root / "comparison.json"
        if path.exists():
            record = read_json(path)
            report = record["report"]
            expected_text = json.dumps(record, ensure_ascii=False, indent=2, allow_nan=False)+"\n"
            if record["report_sha256"] != digest_json(report) or path.read_text(encoding="utf-8") != expected_text:
                raise ValueError("Comparison file changed")
            if any(record.get(key) != value for key, value in comparison_inputs.items()):
                raise ValueError("Comparison inputs differ from the current evaluation or candidate")
        else:
            report = trial.compare(prepared.evaluation, prepared.comparison_source, fixed, root / "candidate/logistic.json",
                context["evaluation_period_utc"], context["targets"]["T-RET-04"],
                minimum_visits_per_label=context["targets"]["T-RET-02"]["conversion_sessions_per_label"],
                model_versions={"current": context["current_version"], "candidate": candidate})
            report = {**report, "run_id": context["run_id"], "current_version": context["current_version"],
                      "candidate_version": candidate}
            trial.verify_inputs(prepared)
            trial.baseline_models(prepared.spec)
            self.identity(context, candidate)
            pin(path, {"report": report, "report_sha256": digest_json(report), **comparison_inputs})
        self.decision(context, candidate, report)
        return report

    @staticmethod
    def decision(context, candidate, report):
        if (report.get("run_id"), report.get("current_version"), report.get("candidate_version")) != (
                context["run_id"], context["current_version"], candidate):
            raise ValueError("Comparison belongs to another run or candidate")
        return conversion_run_decision(report, context["targets"], cutoff_utc=context["cutoff_utc"],
            evaluation_period=context["evaluation_period_utc"],
            model_versions={"current": context["current_version"], "candidate": candidate})

    def registration_inputs(self, context, candidate):
        report = self.compare(context, candidate)
        if self.decision(context, candidate, report) != "candidate":
            raise ValueError("Only an eligible evaluated candidate may be registered")
        root, training = self.identity(context, candidate)
        from ml.trial_registry import training_cutoff
        metrics = report["evaluation"]["all"]["models"]["candidate"]
        from ml.retraining.frozen_input import source_context
        actual_context = source_context(context)
        receipt = {"deploy_version": candidate, "feature_version": training["input_version"],
                   "dataset_version": actual_context["snapshot_id"], "sample_version": context["sample_version"],
                   "train_cutoff_at": training_cutoff(training), "code_version": training_commit(context),
                   "input_tables": (actual_context['source_files'] if actual_context.get('input_format') is not None
                                    else actual_context["delta_versions"]),
                   "model_sha256": training["models"]["logistic"]["sha256"],
                   "metrics": metrics}
        if actual_context.get('input_format') is not None:
            receipt.update(input_format=actual_context['input_format'], quality_receipt=actual_context['quality_receipt'])
        from ml.trial_registry import tags_for, training_files
        tags_for("conversion_model", receipt)
        training_files("conversion_model", root/"candidate", receipt, None)
        pin(root / "registration-inputs.json", receipt)
        return root/"candidate", receipt

    def register_candidate(self, context, candidate):
        folder, receipt = self.registration_inputs(context, candidate)
        import boto3
        import mlflow
        from ml.trial_registry import register_trial
        uri = os.environ["MLFLOW_TRACKING_URI"]
        mlflow.set_tracking_uri(uri)
        mlflow.set_registry_uri(uri)
        result = register_trial(boto3.client("s3"), os.environ["MODEL_BUCKET"], context["run_id"],
            mlflow.MlflowClient(tracking_uri=uri, registry_uri=uri), os.environ["MLFLOW_EXPERIMENT_ID"],
            "conversion_model", folder, receipt, shared=True)
        if (result["conversion_model_version"] != candidate
                or result["production_before"] != result["production_after"]):
            raise ValueError("Registration returned another candidate or changed production")
        pin(self.directory(context)[0]/"registration-result.json", result)

    def live_feature_version(self, context):
        self.directory(context)
        value = self.validation.live_feature_version(context) if self.validation is not None else None
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Missing actual online purchase feature definition")
        return value

    def serving_validation_passed(self, context, candidate):
        from ml.retraining.service_validation import local_evidence
        with local_evidence():
            root, training = self.identity(context, candidate)
            if self.validation is None or self.validation.live_feature_version(context) != training["input_version"]:
                return False
            result = read_json(root / "registration-result.json")
        if not isinstance(result, dict) or result.get("conversion_model_version") != candidate:
            raise ValueError("Service validation refers to a different registered candidate")
        from mlops.model_versions import configured_publisher, feature
        current = configured_publisher("conversion_model").current()
        if (not isinstance(current, dict) or current.get("conversion_model_version") != context["current_version"]
                or not isinstance(current.get("settings"), dict) or "input_version" not in current["settings"]):
            return False
        if feature(current, "conversion_model") != training["input_version"]:
            return False
        return self.validation.serving_validation_passed(context, candidate, result) is True


def create_worker(*, manifest=None, output_root=None):
    """Called lazily by ConfiguredWorker inside a task; no DB or registration call."""
    validation = os.environ.get("ML_CONVERSION_VALIDATION_FACTORY")
    if manifest is not None:
        from ml.retraining.cutoff_inputs import verified_file
        from ml.retraining.model_inputs import checked_manifest
        inputs = checked_manifest(manifest)["worker_inputs"]
        snapshot = Path(inputs["snapshot"])
        if not snapshot.is_absolute() or ".." in snapshot.parts:
            raise ValueError("The cutoff snapshot must use an absolute path")
        return ConversionWorker(manifest["path"], snapshot, verified_file(inputs["samples"]), output_root,
            spec_sha256=manifest["sha256"], team_labels=verified_file(inputs["team_labels"]),
            confirmations=verified_file(inputs["confirmations"]) if "confirmations" in inputs else None,
            visit_close_basis=os.environ.get("ML_CONVERSION_VISIT_CLOSE_BASIS", "first_closed_second"),
            validation=factory(validation, manifest=manifest) if validation else None)
    return ConversionWorker(os.environ["ML_CONVERSION_RUN_SPEC"], os.environ["ML_CONVERSION_SNAPSHOT"],
        os.environ["ML_CONVERSION_SAMPLES"], os.environ["ML_RETRAINING_OUTPUT_ROOT"],
        spec_sha256=os.environ["ML_CONVERSION_SPEC_SHA256"], team_labels=os.environ.get("ML_CONVERSION_TEAM_LABELS"),
        confirmations=os.environ.get("ML_CONVERSION_CONFIRMATIONS"),
        visit_close_basis=os.environ.get("ML_CONVERSION_VISIT_CLOSE_BASIS", "first_closed_second"),
        validation=factory(validation) if validation else None)
