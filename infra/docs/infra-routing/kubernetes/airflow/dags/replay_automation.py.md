# kubernetes/airflow/dags/replay_automation.py

| 항목 | 내용 |
|---|---|
| 경로 | [replay_automation.py](../../../../../srcs/kubernetes/airflow/dags/replay_automation.py) |
| 시그니처 | `def replay_services(*, daily=...)` · `def worker(*, daily=...)` · `class TriggerTraining(TriggerDagRunOperator)` · `def TriggerTraining.execute(self, context)` · `def close_day()` |
| 파라미터 | `daily` · `self` · `context` |
| 호출 | `DAG` · `TriggerTraining` · `close_day` · `datetime` · `worker` · `Config` · `ReplaySchedule.from_env` · `boto3.client` · `clock_client` · `k8s.V1Container` · `k8s.V1EnvVar` · `k8s.V1EnvVarSource` · `k8s.V1Pod` · `k8s.V1PodSpec` · `k8s.V1ResourceRequirements` · `k8s.V1SecretKeySelector` · `k8s.V1SecretVolumeSource` · `k8s.V1Volume` · `k8s.V1VolumeMount` · `mounts.append` · `volumes.append` · `AirflowSkipException` · `next_training` · `os.stat` · `replay_services` · `super` · `due_now` · `get_current_context` · `poll_daily` · `str` |
| 기능 | Watch replay time and dispatch the shared training DAG from validated ML inputs. |
