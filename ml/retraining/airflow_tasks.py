"""Attach model-owned tasks to the infra-owned Airflow 3 DAG."""

from ml.retraining.steps import (
    conversion_run_decision, conversion_window, recommendation_decision, recommendation_window, run_inputs,
    validate_training_input,
)


def add_model_tasks(model, request, audit, targets, worker, *, release_candidate=None):
    """Build one model path. request/audit can be upstream XComs. worker's methods run in the task worker."""
    from airflow.sdk import get_current_context, task, task_group

    if model not in {"rec_model", "conversion_model"}:
        raise ValueError("Unknown model")

    @task_group(group_id=model)
    def path():
        @task
        def gate(spec, quality, policy):
            if spec["model"] != model:
                raise ValueError("Request belongs to a different model")
            if get_current_context()["dag"].max_active_runs != 1:
                raise ValueError("The shared DAG must have max_active_runs=1")
            if model == "conversion_model":
                conversion_window(spec["cutoff_utc"], spec.get("evaluation_period_utc"))
            return run_inputs(spec, quality, policy)

        @task
        def prepare(context):
            return validate_training_input(context, worker.training_input(context))

        @task
        def relations(context, selected):
            return worker.build_relations(context, selected)

        @task
        def train(context, selected, retriever):
            candidate = worker.train(context, selected, retriever)
            if not isinstance(candidate, str) or not candidate or candidate == context["current_version"]:
                raise ValueError("Expected a distinct candidate version")
            return candidate

        @task
        def compare(context, candidate):
            report = worker.compare(context, candidate)
            if (report.get("current_version"), report.get("candidate_version"), report.get("run_id")) != (
                    context["current_version"], candidate, context["run_id"]):
                raise ValueError("Evaluation refers to a different run or bundle")
            if model == "conversion_model":
                decision = conversion_run_decision(
                    report, context["targets"], cutoff_utc=context["cutoff_utc"],
                    evaluation_period=context["evaluation_period_utc"],
                    model_versions={"current": context["current_version"], "candidate": candidate},
                )
            else:
                recommendation_window(context, report["evaluation_period_utc"])
                decision = recommendation_decision(report, context["targets"])
            return {"decision": decision, "candidate": candidate}

        @task
        def register(context, result):
            if result["decision"] == "candidate":
                worker.register_candidate(context, result["candidate"])
            return result

        @task(retries=2, retry_delay=10)
        def apply(context, result):
            if result["decision"] != "candidate":
                if release_candidate:
                    release_candidate(context, result["candidate"])
                return result["decision"]
            candidate = result["candidate"]
            # A successful offline decision makes a candidate eligible for validation.
            if worker.serving_validation_passed(context, candidate) is not True:
                if release_candidate:
                    release_candidate(context, candidate)
                return "defer"
            # The publisher verifies the expected old version and is retry-safe for this run ID.
            previous = worker.switch(context, candidate)
            try:
                if worker.serving_version_is_healthy(context, candidate) is True:
                    return "switched"
            except Exception:
                worker.rollback(context, candidate, previous)
                raise
            worker.rollback(context, candidate, previous)
            return "rolled_back"

        frozen = gate(request, audit, targets)
        selected = prepare(frozen)
        table = relations(frozen, selected) if model == "rec_model" else None
        candidate = train(frozen, selected, table)
        return apply(frozen, register(frozen, compare(frozen, candidate)))

    return path()
