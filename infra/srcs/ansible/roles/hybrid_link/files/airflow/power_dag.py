"""Appended only to the opt-in power overlay. The scheduler needs no AWS SDK."""


def run_power(action, location):
    import os
    import sys
    from airflow.sdk import get_current_context

    if location() != "hybrid":
        return
    directory = "/run/airflow-hybrid"
    if not os.path.isfile(directory + "/lifecycle.py"):
        raise RuntimeError("Missing hybrid power task policy or code volume")
    sys.path.insert(0, directory)
    from lifecycle import begin, finish

    context = get_current_context()
    handler = begin if action == "start" else finish
    handler(context["ti"], context["dag_run"].run_id)


def install_power(dag, location):
    from datetime import timedelta
    from airflow.sdk import task

    @task(task_id="hybrid_start", retries=0, execution_timeout=timedelta(minutes=10))
    def start_training_host():
        run_power("start", location)

    @task(task_id="hybrid_stop", trigger_rule="all_done", retries=2,
          retry_delay=timedelta(seconds=30), execution_timeout=timedelta(minutes=8))
    def stop_training_host():
        run_power("stop", location)

    with dag:
        start = start_training_host().operator
        stop = stop_training_host().operator
    start >> stop
    for gate in ("rec_model.prepare", "conversion_model.prepare", "rec_model.relations"):
        dag.get_task(gate) >> start
    comparisons = [dag.get_task(name + ".compare") for name in ("rec_model", "conversion_model")]
    comparisons >> stop
    # A successful all_done cleanup must never hide a failed model or authorize publication.
    for model in ("rec_model", "conversion_model"):
        start >> dag.get_task(model + ".train") >> stop
        register = dag.get_task(model + ".register")
        stop >> register
        for comparison in comparisons:
            if comparison.task_id not in register.upstream_task_ids:
                comparison >> register
