"""Local scheduler-state test with synthetic stages. Add only this file to a temporary DAG bundle."""

import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from airflow.sdk import DAG

from ml.retraining.airflow_tasks import add_model_tasks
from ml.retraining.steps import load_targets
from ml.retraining.tests.test_steps import purchase_report, quality, recommendation_report, request, selection


def synthetic_cutoff_claim(context, selected):
    """Only task states are tested here; conditional S3 claims have their own test."""


class SyntheticWorker:
    def __init__(self, case):
        self.case = case

    def training_input(self, context):
        return selection(context)

    def build_relations(self, context, selected):
        return "synthetic-relation"

    def train(self, context, selected, retriever):
        expected = "synthetic-relation" if context["model"] == "rec_model" else None
        assert retriever == expected
        return "synthetic-candidate"

    def compare(self, context, candidate):
        assert candidate == "synthetic-candidate"
        if context["model"] == "conversion_model":
            report = purchase_report()
            report["decision"]["model_versions"] = {"current": context["current_version"], "candidate": candidate}
            if self.case == "small":
                report["evaluation"]["all"]["purchase_visits"] = 99
        else:
            report = recommendation_report()
            if self.case == "keep":
                report["relation"]["ndcg"]["comparison"]["mean_delta"] = -.01
        return {**report, "current_version": context["current_version"], "candidate_version": candidate,
                "run_id": context["run_id"]}

    def register_candidate(self, context, candidate):
        assert self.case not in {"keep", "small"}

    def serving_validation_passed(self, context, candidate):
        return True

    def switch(self, context, candidate):
        assert self.case in {"replace", "rollback"}
        return "synthetic-before"

    def serving_version_is_healthy(self, context, candidate):
        return self.case != "rollback"

    def published_recommendation_passed(self, context, candidate):
        return self.case == "replace"

    def rollback(self, context, candidate, previous):
        assert self.case == "rollback" and previous == "synthetic-before"


class RealRankerWorker(SyntheticWorker):
    """Delegate ML work to an isolated Python with the team's ranker libraries."""

    def execute(self, stage, *args):
        proc = subprocess.run([os.environ["ML176_RANK_PYTHON"], "-m",
                               "ml.retraining.tests.test_recommendation_stages", stage],
                              input=json.dumps(args), text=True, stdout=subprocess.PIPE, check=True)
        return json.loads(proc.stdout)

    def training_input(self, context):
        return {**selection(context), "sample_user_list_sha256": self.execute("sample_sha")}

    def build_relations(self, context, selected):
        return "rel-new"

    def train(self, context, selected, retriever):
        return self.execute("train", context, selected, retriever)

    def compare(self, context, candidate):
        return self.execute("compare", context, candidate)


CASES = {
    "violation": ("rec_model", None), "execution_error": ("rec_model", None),
    "missing_check": ("rec_model", None), "replace": ("rec_model", "switched"),
    "keep": ("rec_model", "keep"), "small": ("conversion_model", "defer"),
    "rollback": ("conversion_model", "rolled_back"),
}
if os.environ.get("ML176_RANK_PYTHON"):
    if not os.environ.get("ML176_RANK_OUTPUT"):
        raise ValueError("Configure a fresh ML176_RANK_OUTPUT for the real-ranker test")
    CASES["real_ranker"] = ("rec_model", "defer")
if os.environ.get("ML176_ONLY_REAL_RANKER") == "1":
    CASES = {"real_ranker": CASES["real_ranker"]}
for case, (model, expected) in CASES.items():
    with DAG("ml176_local_" + case, schedule=None, start_date=datetime(2025, 1, 1, tzinfo=timezone.utc),
             max_active_runs=1, catchup=False) as graph:
        audit = quality()
        if expected is None:
            audit.update(status=case, downstream_allowed=False)
        targets = load_targets()
        targets["T-RET-08"].update(minimum_ndcg_gain=.01, maximum_auxiliary_drop=.01)
        worker = RealRankerWorker(case) if case == "real_ranker" else SyntheticWorker(case)
        spec = request(model)
        if model == "conversion_model":
            spec["evaluation_period_utc"] = ["2019-11-19T00:00:00Z", "2019-11-22T00:00:00Z"]
        add_model_tasks(model, spec, audit, targets, worker, claim_cutoff=synthetic_cutoff_claim)
        globals()[graph.dag_id] = graph


if __name__ == "__main__":
    from airflow.models.xcom import XComModel
    from airflow.utils.session import create_session

    records = []
    for case, (model, expected) in CASES.items():
        graph = globals()["ml176_local_" + case]
        result = graph.test()
        states = {ti.task_id.rsplit(".", 1)[-1]: str(ti.state) for ti in result.get_task_instances()}
        decision = None
        if expected is None:
            assert result.state == "failed" and states["gate"] == "failed", states
            assert all(value == "upstream_failed" for key, value in states.items() if key != "gate"), states
        else:
            assert result.state == "success" and set(states.values()) == {"success"}, states
            with create_session() as session:
                decision = session.query(XComModel.value).filter_by(
                    key="return_value", dag_id=graph.dag_id, task_id=model + ".apply", run_id=result.run_id,
                ).scalar()
            assert decision == expected, decision
        records.append({"case": case, "model": model, "run_id": result.run_id, "dag_state": str(result.state),
                        "tasks": states, "decision": decision})
    with Path(os.environ["ML_TEST_RESULT"]).open("x", encoding="utf-8") as out:
        worker_type = "real local LightGBM train/compare; synthetic external callbacks" if "real_ranker" in CASES else "synthetic"
        json.dump({"engine": "Airflow 3.4.0 local DAG.test", "worker": worker_type, "cases": records}, out, indent=2)
