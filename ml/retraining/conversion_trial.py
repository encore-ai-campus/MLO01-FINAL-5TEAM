"""Train and compare a purchase candidate on a frozen snapshot without publishing it."""

import argparse
import json
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from tempfile import gettempdir

from threadpoolctl import threadpool_limits

from ml.conversion_model.data_prep.labels import CURRENT_LABEL_VERSION
from ml.conversion_model.data_prep.import_prediction_truth import VISIT_CLOSE_BASES, import_truth
from ml.conversion_model.data_prep.team_data import TeamSnapshot, load_samples
from ml.conversion_model.evaluation.candidate_decision import decision_record
from ml.conversion_model.evaluation.paired import paired_intervals
from ml.conversion_model.evaluation.session_metrics import evaluate
from ml.conversion_model.evaluation.session_order import ordered_predictions
from ml.conversion_model.models.lightgbm.predict import load_booster, predict_lightgbm
from ml.conversion_model.models.logistic.calibration import apply_calibration, validate_calibration
from ml.conversion_model.models.logistic.model import MODEL_FORMAT, LogisticModel, matrix, score_logistic
from ml.conversion_model.models.logistic.training.fit import fit_logistic
from ml.conversion_model.storage import digest, read_json, rows_hash, staging_directory, write_json
from ml.conversion_model.workflows.train_october import DEFAULT_CONFIG, SNAPSHOT_FILES, verify_scores
from ml.retraining.evaluation_provenance import object_sha
from ml.retraining.steps import (
    conversion_run_decision, delta_versions, development_window, load_targets, run_inputs, training_commit,
    utc, validate_quality_audit, validate_training_input,
)


def snapshot_hashes(folder):
    return {name: digest(folder / name) for name in SNAPSHOT_FILES}


def _comparison_inputs(fixed):
    """Use the same saved service model, calibration and cart contract before fitting and at scoring."""
    current = LogisticModel.load(Path(fixed["current"]["model"]))
    if current.model_format != MODEL_FORMAT:
        raise ValueError("Expected the six-input service model")
    calibration = None
    if "calibration" in fixed["current"]:
        calibration = read_json(Path(fixed["current"]["calibration"]))
        validate_calibration(calibration, current.artifact_sha256)
    cart = read_json(Path(fixed["cart"]["rates"]))
    rates = cart.get("cart_rates_without_with") if isinstance(cart, dict) else None
    if (not isinstance(rates, list) or len(rates) != 2
            or any(type(p) not in (float, int) or not 0 <= p <= 1 for p in rates)):
        raise ValueError("Expected two cart probabilities without and with cart actions")
    return current, calibration, rates


def check_comparison_inputs(fixed, rows):
    """Open the required comparison artifacts without fitting or predicting."""
    from ml.conversion_model.models.lightgbm.preprocessor import transform
    _comparison_inputs(fixed)
    if rows:
        tree = fixed["lightgbm"]
        state = read_json(Path(tree["preprocessor"]))
        model = load_booster(Path(tree["model"]))
        if not isinstance(state, dict) or not {"version", "numeric_order", "category_order"} <= state.keys():
            raise ValueError("Missing LightGBM input transformation")
        if model.feature_name() != state["numeric_order"] + state["category_order"]:
            raise ValueError("LightGBM and transformer feature orders differ")
        transform(rows[0], state)


def compare(rows, source, fixed, candidate_path, window, policy, *, minimum_visits_per_label=100, model_versions=None):
    parsed = []
    for row in rows:
        prediction = row["event_id"]
        item = {**row, "prediction_id": prediction, "session_id": row["visit_id"], "sequence": row["source_record"]}
        # Older dev exports retain the session seq in the validated action list.
        if getattr(source, 'origin', None) == 'official_event_anchor_with_supplied_session_truth':
            if type(row.get('seq')) is not int or row['seq'] < 1:
                raise ValueError('Missing verified official session action order')
        else:
            actions = source.observations[prediction]["actions"]
            if "seq" in actions[0]:
                item["seq"] = max(a["seq"] for a in actions)
        parsed.append(item)
    order = ordered_predictions(parsed, session_field="session_id", source_field="sequence")
    # The older team evaluator accepts one numeric tie-breaker. Preserve the validated total order.
    for position, index in enumerate(order):
        parsed[index]["sequence"] = position

    model_path = Path(fixed["current"]["model"])
    current, calibration, rates = _comparison_inputs(fixed)
    probabilities = {name: [] for name in ("current", "candidate", "lightgbm")}
    if rows:
        inputs = matrix(rows)
        probabilities["candidate"] = score_logistic(read_json(candidate_path), inputs).tolist()
        probabilities["current"] = score_logistic(read_json(model_path), inputs).tolist()
        if calibration is not None:
            probabilities["current"] = apply_calibration(probabilities["current"], calibration)
        tree = fixed["lightgbm"]
        probabilities["lightgbm"] = predict_lightgbm(load_booster(Path(tree["model"])),
                                                      read_json(Path(tree["preprocessor"])), rows)
    by_id = {name: {r["prediction_id"]: p for r, p in zip(parsed, values, strict=True)}
             for name, values in probabilities.items()}
    scores = evaluate(parsed, by_id, cart_rates_without_with=rates)
    counts = Counter(r["session_id"] for r in parsed)
    interval = paired_intervals(parsed, probabilities["candidate"], probabilities["current"],
                                weights=[1 / counts[r["session_id"]] for r in parsed])
    group = {"rows": scores["prediction_rows"], "purchase_visits": scores["purchase_sessions"],
             "nonpurchase_visits": scores["sessions"] - scores["purchase_sessions"],
             "models": {k: {"average_precision": v["session_weighted_ap"], "brier_score": v["session_weighted_brier"]}
                        for k, v in scores["models"].items()}}
    decision = decision_record(group, interval, current_key="current", candidate_key="candidate",
                               model_versions=model_versions or {"current": current.artifact_sha256, "candidate": digest(candidate_path)},
                               evaluation_period_utc=window, thresholds=policy,
                               minimum_visits_per_label=minimum_visits_per_label)
    decision["evaluation_days_with_data"] = len({(utc(r["event_time_utc"]) - utc(window[0])).days for r in parsed})
    return {"weighting": "equal_per_visit", "period_utc": window, "decision": decision,
            "counts": {"common_rows": len(parsed)}, "common_rows_sha256": rows_hash(rows),
            "evaluation": {"all": group, "session_scores": scores}}


@dataclass
class TrialInputs:
    spec: dict
    context: dict
    snapshot: Path
    samples: Path
    fingerprints: dict
    source: TeamSnapshot
    sample: object
    training: list
    validation: list
    evaluation: list
    evidence: dict
    counts: dict
    evaluation_source: TeamSnapshot = None

    @property
    def comparison_source(self):
        return self.evaluation_source if self.evaluation_source is not None else self.source


def _import_checked(folder_hashes, source, labels, confirmations, replay, snapshot_id, basis):
    with staging_directory(gettempdir()) as temporary:
        receipt = import_truth(labels, replay, temporary / "truth.jsonl", confirmations,
                               visits=source.visits, visit_close_basis=basis, expected_snapshot_id=snapshot_id)
    if receipt["truth_sha256"] != folder_hashes["truth.jsonl"]:
        raise ValueError("Team prediction labels differ from the frozen truth.jsonl")
    return receipt


def _evaluation_files(ref):
    from ml.retraining.cutoff_inputs import scoped_path, verified_file
    if (not isinstance(ref, dict) or set(ref) != {"snapshot", "snapshot_id", "export_sha256",
                                                 "quality_audit", "team_labels", "confirmations"}
            or not isinstance(ref["snapshot"], str)):
        raise ValueError("Incomplete evaluation snapshot references")
    folder = scoped_path(ref["snapshot"])
    for name in SNAPSHOT_FILES:
        scoped_path(folder / name)
    if snapshot_hashes(folder) != ref["export_sha256"]:
        raise ValueError("Evaluation export changed")
    return folder, {k: verified_file(ref[k]) for k in ("quality_audit", "team_labels", "confirmations")}


def _check_cutoff_source(source, cutoff, replay):
    if source.complete_before != cutoff:
        raise ValueError("Training snapshot must end at the exclusive cutoff")
    for records, fields in (
        (source.observations, ("event_time_utc",)),
        (source.truth, ("confirmed_at_utc",)),
        (source.visits, ("started_at_utc", "ended_at_utc", "first_purchase_at_utc",
                         "confirmed_at_utc", "last_event_at_utc")),
    ):
        for row in records.values():
            if row.get("source") != "replay" or row.get("replay_run_id") != replay:
                raise ValueError("Unexpected replay in training snapshot")
            if any(row.get(field) is not None and utc(row[field]) >= cutoff for field in fields):
                raise ValueError("Training snapshot contains data at or after cutoff")
    for row in source.observations.values():
        if any(utc(action["event_time_utc"]) > utc(row["event_time_utc"]) for action in row["actions"]):
            raise ValueError("Action after the prediction time")


def _evaluation_source(ref, context, source, sample, start, end, basis):
    from ml.retraining.replay_sources import evaluation_matches
    folder, files = _evaluation_files(ref)
    replay = context["replay_run_id"]
    snapshot_id = ref["snapshot_id"]
    meta = read_json(folder / "snapshot.json")
    if (not isinstance(snapshot_id, str) or not snapshot_id.strip() or snapshot_id == context["snapshot_id"]
            or meta.get("snapshot_id") != snapshot_id or meta.get("source") != "replay"
            or meta.get("replay_run_id") != replay or meta.get("sample") != sample.identity()
            or not evaluation_matches(context, meta)):
        raise ValueError("Evaluation snapshot identity differs from replay, sample or Delta versions")
    audit = read_json(files["quality_audit"])
    # The monthly audit belongs to the source replay, never to the scheduled training run.
    validate_quality_audit(audit, replay, snapshot_id)
    if delta_versions(audit) != delta_versions(meta):
        raise ValueError("Evaluation audit has different Delta versions")
    evaluation = TeamSnapshot.load(folder)
    if (evaluation.input_version != source.input_version or evaluation.label_version != source.label_version
            or not evaluation.observation_start <= start < end <= evaluation.complete_before):
        raise ValueError("Evaluation data version or time coverage differs")
    receipt = _import_checked(ref["export_sha256"], evaluation, files["team_labels"],
                              files["confirmations"], replay, snapshot_id, basis)
    return evaluation, {"snapshot_id": snapshot_id, "export_sha256": dict(ref["export_sha256"]),
                        "reference_sha256": object_sha(ref),
                        "quality_audit_sha256": ref["quality_audit"]["sha256"],
                        "prediction_truth_import": receipt, "period_utc": context["evaluation_period_utc"]}


def _training_source(spec, context, snapshot, team_labels, confirmations):
    fingerprints = snapshot_hashes(snapshot)
    if spec["export_sha256"] != fingerprints:
        raise ValueError("Team export differs from pinned snapshot")
    from ml.retraining.replay_sources import development
    replay_run = development(context)
    if "replay_sources" in context and "evaluation_snapshot" not in spec:
        raise ValueError("Separate evaluation snapshot required for archived training")
    if ((replay_run is None) != (team_labels is None)
            or (confirmations is not None and team_labels is None)):
        raise ValueError("The team labels Parquet and request.replay_run_id must be supplied together")
    return fingerprints, replay_run


def prepare(spec, snapshot, samples, targets, *, team_labels=None, confirmations=None, visit_close_basis='deadline'):
    """Validate the existing frozen export and prediction truth without fitting or scoring."""
    context = run_inputs(spec["request"], spec["quality_audit"], targets)
    if context["model"] != "conversion_model":
        raise ValueError("Expected a conversion_model run")
    separate = "evaluation_snapshot" in spec
    if separate and ("frozen_input" in context or "ml_input_binding" in context
                     or context.get("evaluation_mode", "replay") != "replay"
                     or not context.get("replay_run_id") or team_labels is None or confirmations is None
                     or "evaluation_period_utc" not in context):
        raise ValueError("Separate evaluation requires replay labels and a pinned evaluation period")
    if "frozen_input" in context:
        from ml.retraining.frozen_input import (
            bind_selection, source_context, verify_current_training, verify_official_sample,
        )
        actual_context = source_context(context)
        official = verify_official_sample(context, samples)
        fixed, _ = baseline_models(spec)
        official["current_training_sha256"] = verify_current_training(context, fixed)
        frozen = context["frozen_input"]
        source_spec = {**spec, "request": frozen["request"], "quality_audit": frozen["quality_audit"]}
        if actual_context.get('input_format') is not None and 'official_preparation' not in spec:
            raise ValueError('Parquet quality requires the official session-truth preparation, not API prediction truth')
        if 'official_preparation' in spec:
            if team_labels is not None or confirmations is not None:
                raise ValueError('Do not mix official session-truth preparation with API prediction truth files')
            from ml.retraining.official_purchase import prepare_official_trial
            prepared = prepare_official_trial(source_spec, actual_context, snapshot, samples, targets)
        else:
            prepared = prepare(source_spec, snapshot, samples, targets, team_labels=team_labels,
                               confirmations=confirmations, visit_close_basis=visit_close_basis)
        if prepared.context != actual_context:
            raise ValueError("Frozen export differs from the audited source request")
        prepared.evidence = validate_training_input(context, bind_selection(
            context, {**prepared.evidence, **official}))
        prepared.context, prepared.spec = context, spec
        verify_inputs(prepared)
        return prepared
    if 'official_preparation' in spec:
        raise ValueError('Official preparation requires the separately audited demo frozen_input contract')
    fingerprints, replay_run = _training_source(spec, context, snapshot, team_labels, confirmations)
    truth_import = None
    scope = None
    snapshot_data = TeamSnapshot.load(snapshot)
    if team_labels is not None:
        if not isinstance(replay_run, str) or not replay_run.strip():
            raise ValueError("Expected a nonempty replay_run_id for team labels")
        truth_import = _import_checked(fingerprints, snapshot_data, team_labels, confirmations,
                                      replay_run, context["snapshot_id"], visit_close_basis)
        scope = ("replay", replay_run)
    training = spec["training"]
    if training["training_bps"] != {"logistic": 200} or training["validation_bps"] != 200:
        raise ValueError("Train the 2% logistic candidate with the same validation sample")
    start, end = development_window(*map(utc, training["training_period_utc"]))
    valid_start, valid_end = development_window(*map(utc, training["validation_period_utc"]))
    eval_start, eval_end = development_window(*map(utc, spec["evaluation_period_utc"]))
    if ("evaluation_period_utc" in context
            and tuple(map(utc, context["evaluation_period_utc"])) != (eval_start, eval_end)):
        raise ValueError("Purchase spec differs from the pinned evaluation period")
    if not start < end <= valid_start < valid_end <= utc(context["cutoff_utc"]) <= eval_start < eval_end:
        raise ValueError("Training or model selection reads beyond the frozen cutoff")
    sample = load_samples(samples)[200]
    metadata = read_json(snapshot / "snapshot.json")
    if scope is not None and not {"snapshot_id", "delta_versions"} <= metadata.keys():
        raise ValueError("Team prediction labels require a snapshot ID and pinned Delta versions in the export")
    if ("snapshot_id" in metadata and metadata["snapshot_id"] != context["snapshot_id"]
            or "delta_versions" in metadata and delta_versions(metadata) != context["delta_versions"]):
        raise ValueError("Team export refers to a different snapshot or Delta version")
    if (snapshot_data.input_version != "sequence-input-v1" or snapshot_data.label_version != CURRENT_LABEL_VERSION
            or ("sample" in metadata and metadata["sample"] != sample.identity())
            or (not separate and eval_end > snapshot_data.complete_before)):
        raise ValueError("Wrong input or label version, sample, or incomplete evaluation")
    if separate:
        if (metadata.get("source") != "replay" or metadata.get("replay_run_id") != replay_run
                or metadata.get("sample") != sample.identity()):
            raise ValueError("Training snapshot requires the same replay and sample")
        _check_cutoff_source(snapshot_data, utc(context["cutoff_utc"]), replay_run)
    rows, training_counts = snapshot_data.rows(sample, start, end, scope=scope)
    eligible = [row for row in rows if row["logistic_valid"]]
    validation, validation_counts = snapshot_data.rows(sample, valid_start, valid_end, scope=scope)
    validation = [row for row in validation if row["logistic_valid"]]
    evaluation_source = snapshot_data
    if separate:
        evaluation_source, evaluation_proof = _evaluation_source(
            spec["evaluation_snapshot"], context, snapshot_data, sample, eval_start, eval_end, visit_close_basis)
    eval_scope = ("replay", context["replay_run_id"]) if separate else scope
    evaluated, evaluation_counts = evaluation_source.rows(sample, eval_start, eval_end, scope=eval_scope)
    evaluated = [row for row in evaluated if row["logistic_valid"] and row["lightgbm_valid"]]
    if separate and any(row["event_id"] in snapshot_data.observations for row in evaluated):
        raise ValueError("Evaluation prediction already present in the cutoff snapshot")
    if any({r["label"] for r in split} != {0, 1} for split in (eligible, validation)):
        raise ValueError("Both labels required for fitting and model selection")
    sessions = [{r["visit_id"] for r in split} for split in (eligible, validation, evaluated)]
    if sessions[0] & sessions[1] or sessions[0] & sessions[2] or sessions[1] & sessions[2]:
        raise ValueError("Train, validation and evaluation share a session")
    evidence = validate_training_input(context, {
        **({'replay_run_id': replay_run} if replay_run is not None else {}),
        "snapshot_id": context["snapshot_id"], "delta_versions": context["delta_versions"],
        "sample_bps": sample.basis_points, "sample_version": sample.version,
        "last_training_event_utc": max(utc(r["event_time_utc"]) for r in eligible).isoformat(),
        "last_label_confirmed_at_utc": max(utc(r["label_available_at_utc"]) for r in eligible).isoformat(),
    })
    if truth_import is not None:
        evidence["prediction_truth_import"] = truth_import
    if separate:
        evidence["evaluation_snapshot"] = evaluation_proof
    evidence["model_input_issues"] = {
        "training": training_counts["model_input_issues"],
        "validation": validation_counts["model_input_issues"],
        "evaluation": evaluation_counts["model_input_issues"],
    }
    prepared = TrialInputs(spec, context, snapshot, samples, fingerprints, snapshot_data, sample,
                           eligible, validation, evaluated, evidence,
                           {"training": training_counts["status_counts"], "validation": validation_counts["status_counts"],
                            "evaluation": evaluation_counts["status_counts"]})
    if separate:
        prepared.evaluation_source = evaluation_source
    verify_inputs(prepared)
    return prepared


def input_summary(prepared):
    return {"run_id": prepared.context["run_id"], "training_input": prepared.evidence, "sample": prepared.sample.identity(),
            "usable_rows": {"training": len(prepared.training), "validation": len(prepared.validation),
                            "evaluation": len(prepared.evaluation)},
            "label_status_counts": prepared.counts, "trained": False, "published": False}


def verify_inputs(prepared):
    if prepared.evaluation_source is not None:
        if object_sha(prepared.spec.get("evaluation_snapshot")) != prepared.evidence["evaluation_snapshot"]["reference_sha256"]:
            raise ValueError("Evaluation reference changed during execution")
        _evaluation_files(prepared.spec["evaluation_snapshot"])
    if "frozen_input" in prepared.context:
        from ml.retraining.frozen_input import verify_official_sample, verify_current_training
        current = verify_official_sample(prepared.context, prepared.samples)
        fixed, _ = baseline_models(prepared.spec)
        current["current_training_sha256"] = verify_current_training(prepared.context, fixed)
        if any(prepared.evidence["frozen_source"].get(k) != v for k, v in current.items()):
            raise ValueError("Official release identity changed during execution")
    if getattr(prepared.source, 'origin', None) == 'official_event_anchor_with_supplied_session_truth':
        prepared.source.verify()
        if load_samples(prepared.samples)[200].identity() != prepared.sample.identity():
            raise ValueError('Official sample changed during the trial')
        return
    if (snapshot_hashes(prepared.snapshot) != prepared.fingerprints
            or load_samples(prepared.samples)[200].identity() != prepared.sample.identity()):
        raise ValueError("Pinned inputs changed during execution")


def baseline_models(spec):
    fixed = spec["baseline_models"]
    if (set(fixed) != {"current", "lightgbm", "cart"} or set(fixed["lightgbm"]) != {"model", "preprocessor"}
            or set(fixed["cart"]) != {"rates"} or set(fixed["current"]) not in ({"model"}, {"model", "calibration"})):
        raise ValueError("Expected fixed current, LightGBM and cart comparison artifacts")
    baseline_hashes = {key: {role: digest(Path(file)) for role, file in entry.items()}
                       for key, entry in fixed.items()}
    if baseline_hashes != spec["baseline_sha256"]:
        raise ValueError("Baseline differs from the submitted files")
    return fixed, baseline_hashes


def train_candidate(prepared, models):
    """Fit only the candidate; held-out evaluation is a separate callback."""
    commit = training_commit(prepared.context) if prepared.context.get("code_version") is not None else None
    verify_inputs(prepared)
    models.mkdir(parents=True)
    path = models / "logistic.json"
    valid_x = matrix(prepared.validation)
    c = read_json(DEFAULT_CONFIG)["logistic_c"]
    with threadpool_limits(limits=2):
        fitted = fit_logistic(matrix(prepared.training), [r["label"] for r in prepared.training], valid_x,
                              [r["label"] for r in prepared.validation], path, regularization=(c,))
    LogisticModel.load(path)
    reloaded = verify_scores(score_logistic(fitted, valid_x), score_logistic(read_json(path), valid_x), "candidate")
    training = prepared.spec["training"]
    report = {"training_period_utc": training["training_period_utc"], "validation_period_utc": training["validation_period_utc"],
              "snapshot_sha256": prepared.fingerprints, "input_version": prepared.source.input_version,
              "label_version": prepared.source.label_version, "training_input": prepared.evidence,
              "sample": prepared.sample.identity(), "train_cutoff_at": prepared.evidence["last_training_event_utc"],
              "models": {"logistic": {"sha256": digest(path), "sample": prepared.sample.identity(), "selected_c": c,
                                      "train_rows": len(prepared.training), "validation_rows": len(prepared.validation),
                                      "validation_predictions": reloaded}}}
    if commit is not None:
        report["training_code"] = {"git_commit": commit}
    verify_inputs(prepared)
    write_json(models / "report.json", report)
    return report


def execute(spec, snapshot, samples, output, targets, *, team_labels=None, confirmations=None, check_only=False,
            visit_close_basis='deadline'):
    if not check_only and output.exists():
        raise FileExistsError(output)
    prepared = prepare(spec, snapshot, samples, targets, team_labels=team_labels, confirmations=confirmations,
                       visit_close_basis=visit_close_basis)
    if check_only:
        return input_summary(prepared)
    context, evidence = prepared.context, prepared.evidence
    fixed, baseline_hashes = baseline_models(spec)
    with staging_directory(output.parent) as staging, threadpool_limits(limits=2):
        result = staging / "result"
        models = result / "candidate"
        path = models / "logistic.json"
        report = train_candidate(prepared, models)
        compared = compare(prepared.evaluation, prepared.comparison_source, fixed, path, spec["evaluation_period_utc"], targets["T-RET-04"],
                           minimum_visits_per_label=targets["T-RET-02"]["conversion_sessions_per_label"])
        (result / "evaluation").mkdir()
        write_json(result / "evaluation" / "report.json", compared)
        verify_inputs(prepared)
        baseline_models(spec)
        final = {"run_id": context["run_id"], "snapshot_id": context["snapshot_id"],
                 "cutoff_utc": context["cutoff_utc"], "training_input": evidence, "sample": prepared.sample.identity(),
                 "current_version": context["current_version"], "baseline_sha256": baseline_hashes,
                 "candidate_sha256": report["models"]["logistic"]["sha256"],
                 "decision": conversion_run_decision(
                     compared, targets, cutoff_utc=context["cutoff_utc"],
                     evaluation_period=spec["evaluation_period_utc"],
                     model_versions={"current": baseline_hashes["current"]["model"], "candidate": digest(path)},
                 ), "published": False}
        write_json(result / "decision.json", final)
        result.rename(output)
    return final


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    for parameter in ("spec", "snapshot", "samples"):
        cli.add_argument("--" + parameter, type=Path, required=True)
    mode = cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--output", type=Path)
    mode.add_argument("--check-inputs", action="store_true", help="Check data inputs and exit before fitting")
    cli.add_argument("--team-labels", type=Path, help="Verify the frozen truth against a team prediction-label Parquet")
    cli.add_argument("--confirmations", type=Path, help="Optional replay label availability times")
    cli.add_argument("--visit-close-basis", choices=VISIT_CLOSE_BASES, default="deadline")
    cli.add_argument("--targets", type=Path)
    args = cli.parse_args()
    print(json.dumps(execute(read_json(args.spec), args.snapshot, args.samples, args.output,
                             load_targets(args.targets), team_labels=args.team_labels,
                             confirmations=args.confirmations, check_only=args.check_inputs,
                             visit_close_basis=args.visit_close_basis), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
