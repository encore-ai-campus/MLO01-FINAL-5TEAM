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
from ml.retraining.steps import conversion_run_decision, delta_versions, development_window, load_targets, run_inputs, training_commit, utc, validate_training_input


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


def prepare(spec, snapshot, samples, targets, *, team_labels=None, confirmations=None, visit_close_basis='deadline'):
    """Validate the existing frozen export and prediction truth without fitting or scoring."""
    context = run_inputs(spec["request"], spec["quality_audit"], targets)
    if context["model"] != "conversion_model":
        raise ValueError("Expected a conversion_model run")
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
    fingerprints = snapshot_hashes(snapshot)
    if spec["export_sha256"] != fingerprints:
        raise ValueError("Team export differs from pinned snapshot")
    replay_run = context.get("replay_run_id")
    if ((replay_run is None) != (team_labels is None)
            or (confirmations is not None and team_labels is None)):
        raise ValueError("The team labels Parquet and request.replay_run_id must be supplied together")
    truth_import = None
    scope = None
    snapshot_data = TeamSnapshot.load(snapshot)
    if team_labels is not None:
        if not isinstance(replay_run, str) or not replay_run.strip():
            raise ValueError("Expected a nonempty replay_run_id for team labels")
        with staging_directory(gettempdir()) as temporary:
            truth_import = import_truth(team_labels, replay_run, temporary / "truth.jsonl", confirmations,
                                        visits=snapshot_data.visits, visit_close_basis=visit_close_basis,
                                        expected_snapshot_id=context["snapshot_id"])
        if truth_import["truth_sha256"] != fingerprints["truth.jsonl"]:
            raise ValueError("Team prediction labels differ from the frozen truth.jsonl")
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
            or eval_end > snapshot_data.complete_before):
        raise ValueError("Wrong input or label version, sample, or incomplete evaluation")
    rows, training_counts = snapshot_data.rows(sample, start, end, scope=scope)
    eligible = [row for row in rows if row["logistic_valid"]]
    validation, validation_counts = snapshot_data.rows(sample, valid_start, valid_end, scope=scope)
    validation = [row for row in validation if row["logistic_valid"]]
    evaluated, evaluation_counts = snapshot_data.rows(sample, eval_start, eval_end, scope=scope)
    evaluated = [row for row in evaluated if row["logistic_valid"] and row["lightgbm_valid"]]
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
    evidence["model_input_issues"] = {
        "training": training_counts["model_input_issues"],
        "validation": validation_counts["model_input_issues"],
        "evaluation": evaluation_counts["model_input_issues"],
    }
    prepared = TrialInputs(spec, context, snapshot, samples, fingerprints, snapshot_data, sample,
                           eligible, validation, evaluated, evidence,
                           {"training": training_counts["status_counts"], "validation": validation_counts["status_counts"],
                            "evaluation": evaluation_counts["status_counts"]})
    verify_inputs(prepared)
    return prepared


def input_summary(prepared):
    return {"run_id": prepared.context["run_id"], "training_input": prepared.evidence, "sample": prepared.sample.identity(),
            "usable_rows": {"training": len(prepared.training), "validation": len(prepared.validation),
                            "evaluation": len(prepared.evaluation)},
            "label_status_counts": prepared.counts, "trained": False, "published": False}


def verify_inputs(prepared):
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
        compared = compare(prepared.evaluation, prepared.source, fixed, path, spec["evaluation_period_utc"], targets["T-RET-04"],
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
