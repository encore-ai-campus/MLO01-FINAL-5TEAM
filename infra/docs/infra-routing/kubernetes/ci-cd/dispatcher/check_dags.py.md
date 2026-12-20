# kubernetes/ci-cd/dispatcher/check_dags.py

| 항목 | 내용 |
|---|---|
| 경로 | [check_dags.py](../../../../../srcs/kubernetes/ci-cd/dispatcher/check_dags.py) |
| 시그니처 | `def check_release_gate(training, trigger)` · `def check_release_gate.switching(path, *args, **kwargs)` · `def check_replay_routing(dag)` · `def check_daily_worker()` · `def check_daily_worker.context()` · `def load_dags()` · `def check_worker(training)` · `def main(role)` |
| 파라미터 | `training` · `trigger` · `path` · `args` · `kwargs` · `dag` · `role` |
| 호출 | `main` · `ValueError` · `patch.object` · `training.get_task` · `trigger.execute` · `stat` · `dag.get_task` · `daily.executor_config.get` · `trigger.executor_config.get` · `AssertionError` · `Mock` · `check_replay_routing` · `datetime.now` · `dict` · `find_spec` · `nullcontext` · `patch` · `patch.dict` · `print` · `runpy.run_path` · `task.python_callable` · `which` · `Path` · `check_release_gate` · `dags.items` · `isinstance` · `len` · `sorted` · `str` · `train.assert_called_once_with` · `check_daily_worker` · `check_worker` · `load_dags` · `os.environ.update` |
| 기능 | Check the mounted DAGs in the built image, without credentials or a scheduler. |
