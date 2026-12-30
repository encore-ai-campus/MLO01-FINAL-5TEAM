"""Offline check in the pinned Airflow control image. Inputs are two kustomize outputs."""
from copy import deepcopy
from graphlib import TopologicalSorter
import os
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

import yaml


def documents(path):
    return {(d["kind"], d["metadata"]["name"]): d for d in yaml.safe_load_all(Path(path).read_bytes()) if d}


def _check_base(base, candidate):
    configs = {name: obj["data"] for (kind, name), obj in candidate.items() if kind == "ConfigMap"}
    for key, obj in base.items():
        if key not in {("Deployment", "airflow"), ("ConfigMap", "airflow-managed-dags")}:
            assert candidate[key] == obj, key
    original = base["ConfigMap", "airflow-managed-dags"]["data"]
    dags = configs["airflow-managed-dags"]
    assert set(dags) == set(original)
    assert dags["rustfs_d_backup_daily.py"] == original["rustfs_d_backup_daily.py"]
    return configs


def _install_policy(base, candidate, configs, work, *, preserve_trial_279):
    control = deepcopy(candidate["Deployment", "airflow"]["spec"]["template"]["spec"])
    if preserve_trial_279:
        # Remove only the exact external trial wiring before comparing to the GitOps base.
        volumes = control["volumes"]
        dags_volume, = [v for v in volumes if v["name"] == "dags"]
        dags_volume["projected"]["sources"].remove({"configMap": {"name": "trial-279-dag-source"}})
        volumes.remove({"name": "trial-279-templates", "configMap": {"name": "trial-279-templates"}})
        scheduler, = [c for c in control["containers"] if c["name"] == "scheduler"]
        scheduler["volumeMounts"].remove({"name": "trial-279-templates",
                                         "mountPath": "/opt/ml279/templates", "readOnly": True})
        key = "AIRFLOW__KUBERNETES_EXECUTOR__MULTI_NAMESPACE_MODE"
        scheduler["env"].remove({"name": key, "value": "True"})
        scheduler["env"].remove({"name": key + "_NAMESPACE_LIST", "value": "default,ml-trial-279"})
    policy, = [v for v in control["volumes"] if v["name"] == "hybrid-policy"]
    control["volumes"].remove(policy)
    root = work / "config"
    root.mkdir()
    name = "airflow_local_settings.py"
    (root / name).write_text(configs[policy["configMap"]["name"]][name])
    for c in control["containers"]:
        if c["name"] in ("api", "scheduler"):
            mount, = [v for v in c["volumeMounts"] if v["name"] == "hybrid-policy"]
            assert mount["subPath"] == name and mount["readOnly"]
            assert mount["mountPath"] == "/home/ubuntu/airflow/config/" + name
            c["volumeMounts"].remove(mount)
    assert control == base["Deployment", "airflow"]["spec"]["template"]["spec"]


def _load_dag(configs, work):
    os.environ.update(configs["airflow-config"])
    os.environ.update(AIRFLOW_HOME=str(work), AIRFLOW__CORE__LOAD_EXAMPLES="false",
                      AIRFLOW__CORE__EXECUTOR="KubernetesExecutor")
    from airflow import settings
    assert not settings.task_instance_mutation_hook.is_noop
    for filename, content in configs["airflow-managed-dags"].items():
        (work / filename).write_text(content)
    dag = runpy.run_path(str(work / "common_model_retraining.py"))["common_model_retraining"]
    assert dag.dag_id == "common_model_retraining" and dag.max_active_runs == dag.max_active_tasks == 1
    return dag


def _check_graph(dag, configs):
    graph = {op.task_id: op.upstream_task_ids for op in dag.tasks}
    assert len(list(TopologicalSorter(graph).static_order())) == len(dag.tasks)
    if "airflow-hybrid-power" not in configs:
        assert not {"hybrid_start", "hybrid_stop"}.intersection(dag.task_ids)
        return
    start, stop = dag.get_task("hybrid_start"), dag.get_task("hybrid_stop")
    assert start.retries == 0 and stop.retries == 2 and stop.trigger_rule == "all_done"
    assert {"rec_model.prepare", "conversion_model.prepare", "rec_model.relations"} <= start.upstream_task_ids
    for model in ("rec_model", "conversion_model"):
        assert model + ".train" in start.downstream_task_ids
        assert {model + ".train", model + ".compare"} <= stop.upstream_task_ids
        register = dag.get_task(model + ".register")
        assert register.trigger_rule == "all_success"
        assert {"hybrid_stop", "rec_model.compare", "conversion_model.compare"} <= register.upstream_task_ids
    assert all(op.task_id != "hybrid_stop" for op in dag.leaves)
    _check_power_calls(start, stop)


def _check_power_calls(start, stop):
    lifecycle = Mock()
    run = SimpleNamespace(conf={}, run_id="offline")
    context = {"dag_run": run, "ti": Mock()}
    with patch.dict(sys.modules, {"lifecycle": lifecycle}), patch.object(sys, "path", sys.path.copy()), \
         patch.dict(start.python_callable.__globals__, get_current_context=lambda: context), \
         patch("airflow.sdk.get_current_context", return_value=context), patch("os.path.isfile", return_value=True):
        start.python_callable()
        stop.python_callable()
        assert not lifecycle.mock_calls
        run.conf["training_location"] = "hybrid"
        start.python_callable()
        stop.python_callable()
        lifecycle.begin.assert_called_once_with(context["ti"], run.run_id)
        lifecycle.finish.assert_called_once_with(context["ti"], run.run_id)


def _check_mounts(pod, configs, selected):
    c = pod.spec.containers[0]
    mounts = {m.name: m.mount_path for m in c.volume_mounts if m.name.startswith("hybrid-")}
    v = {x.name: x for x in pod.spec.volumes if x.name.startswith("hybrid-")}
    assert set(v) == set(mounts)
    if not selected:
        assert not mounts
        return
    expected = {"hybrid-code": "/run/airflow-hybrid"}
    power = selected in {"hybrid_start", "hybrid_stop"}
    if power:
        expected.update({"hybrid-aws": "/run/hybrid-aws", "hybrid-control": "/run/hybrid-control"})
    if selected != "hybrid_stop":
        expected["hybrid-ssh"] = "/run/hybrid-ssh"
    assert mounts == expected
    for name in expected.keys() - {"hybrid-code"}:
        assert v[name].secret.secret_name == "airflow-" + name
    files = v["hybrid-code"].config_map
    assert files.name == ("airflow-hybrid-power" if power else "airflow-hybrid")
    assert {i.path for i in files.items} == set(configs[files.name])


def _check_mode(dag, configs, template, mode):
    from airflow import settings
    from airflow.models.taskinstance import TaskInstance
    from airflow.providers.cncf.kubernetes.pod_generator import PodGenerator

    standard = template["spec"]["containers"][0]["resources"]
    assert standard == {"requests": {"cpu": "1500m", "memory": "7Gi"}, "limits": {"memory": "10Gi"}}
    selected = {"rec_model.train", "rec_model.compare", "conversion_model.train", "conversion_model.compare"}
    if "airflow-hybrid-power" in configs:
        selected.update({"hybrid_start", "hybrid_stop"})
    assert selected <= set(dag.task_ids)
    lightweight = set()
    run = SimpleNamespace(conf={"training_location": mode} if mode else {})
    for op in dag.tasks:
        before = deepcopy(op.executor_config)
        ti = TaskInstance(op, dag_version_id=uuid4(), run_id="offline")
        settings.task_instance_mutation_hook(ti, dag_run=run)
        ti.refresh_from_task(op, dag_run=run)
        settings.task_instance_mutation_hook(ti, dag_run=run)
        assert op.executor_config == before
        remote = mode == "hybrid" and op.task_id in selected
        if not remote:
            assert ti.executor_config == before
        pod = PodGenerator.construct_pod(
            dag_id=dag.dag_id, task_id=op.task_id, pod_id="offline", try_number=1, kube_image="",
            date=None, args=["test"], pod_override_object=ti.executor_config.get("pod_override"),
            base_worker_pod=PodGenerator.deserialize_model_dict(deepcopy(template)),
            namespace="default", scheduler_job_id="1", run_id="offline")
        c = pod.spec.containers[0]
        assert c.image == configs["airflow-worker-release"]["image"]
        assert c.resources.limits == standard["limits"]
        assert c.resources.requests == {"cpu": "1500m", "memory": "1Gi" if remote else "7Gi"}
        _check_mounts(pod, configs, op.task_id if remote else None)
        if remote:
            lightweight.add(op.task_id)
    assert lightweight == (selected if mode == "hybrid" else set())
    print(mode or "default", len(dag.tasks), "tasks, 1Gi:", sorted(lightweight))


def check(base, candidate, work, *, preserve_trial_279):
    configs = _check_base(base, candidate)
    _install_policy(base, candidate, configs, work, preserve_trial_279=preserve_trial_279)
    dag = _load_dag(configs, work)
    _check_graph(dag, configs)
    template = yaml.safe_load(configs["airflow-executor"]["pod_template_file.yaml"])
    for mode in ("hybrid", "local", None):
        _check_mode(dag, configs, template, mode)

    from airflow import settings
    for dag_id in ("common_model_retraining_283_1218", "common_model_retraining_trial_279",
                   "saved_recommendation_review_trial_279", "replay_automation_283_1218",
                   "performance_decline_retraining", "replay_automation"):
        ti = SimpleNamespace(dag_id=dag_id, task_id="rec_model.train", executor_config={})
        settings.task_instance_mutation_hook(ti, dag_run=SimpleNamespace(conf={"training_location": "hybrid"}))
        assert not ti.executor_config
    print("Existing DAGs and base template preserved")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Verification requires Python assertions")
    with TemporaryDirectory() as folder:
        check(documents(sys.argv[1]), documents(sys.argv[2]), Path(folder),
              preserve_trial_279=sys.argv[3:] == ["--preserve-trial-279"])
