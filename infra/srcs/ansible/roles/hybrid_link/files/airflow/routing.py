"""Appended to the training DAG in the optional overlay. No scheduler-side ML imports."""
import inspect
import os
import sys
from functools import wraps

from airflow.sdk import get_current_context


def location():
    # The image CI calls the original training callable outside any Airflow run.
    try:
        context = get_current_context()
    except RuntimeError:
        if os.environ.get("ML_RETRAINING_OUTPUT_ROOT") or os.path.isdir("/run/hybrid-ssh"):
            raise
        return "local"
    value = context["dag_run"].conf.get("training_location", "local")
    if value not in ("local", "hybrid"):
        raise ValueError("training_location must be local or hybrid")
    return value


def dispatch_remote(task_id, args):
    directory = "/run/airflow-hybrid"
    if not os.path.isfile(directory + "/hybrid_dispatch.py"):
        raise RuntimeError("Missing hybrid pod policy or code volume")
    if directory not in sys.path:
        sys.path.append(directory)
    from hybrid_dispatch import dispatch

    return dispatch(task_id, args)


def route(task_id, original):
    @wraps(original)
    def run(*args, **kwargs):
        if location() == "local":
            if os.path.isdir("/run/hybrid-ssh"):
                raise RuntimeError("Local training cannot run inside a hybrid transfer pod")
            return original(*args, **kwargs)
        bound = inspect.signature(original).bind(*args, **kwargs)
        return dispatch_remote(task_id, list(bound.args))
    return run


def install(dag):
    # Keep run configuration metadata out of the immutable ML input manifest.
    request = dag.get_task("request")
    original = request.python_callable

    @wraps(original)
    def read_request():
        location()
        spec = dict(original())
        spec.pop("training_location", None)
        return spec

    request.python_callable = read_request
    for model in ("rec_model", "conversion_model"):
        for stage in ("train", "compare"):
            task = dag.get_task(f"{model}.{stage}")
            task.python_callable = route(task.task_id, task.python_callable)
