# kubernetes/airflow/dags/rustfs_d_backup_daily.py

| 항목 | 내용 |
|---|---|
| 경로 | [rustfs_d_backup_daily.py](../../../../../srcs/kubernetes/airflow/dags/rustfs_d_backup_daily.py) |
| 시그니처 | `def notify_failure(context)` · `def backup_and_verify()` |
| 파라미터 | `context` |
| 호출 | `CronTriggerTimetable` · `DAG` · `Param` · `Path` · `backup_and_verify` · `k8s.V1Container` · `k8s.V1Pod` · `k8s.V1PodSpec` · `k8s.V1ResourceRequirements` · `k8s.V1SecretVolumeSource` · `k8s.V1Volume` · `k8s.V1VolumeMount` · `pendulum.datetime` · `str` · `Request` · `RuntimeError` · `getattr` · `json.dumps` · `json.load` · `logging.info` · `type` · `urlopen` · `TemporaryDirectory` · `ValueError` · `get_current_context` · `json.loads` · `key.chmod` · `report.get` · `shutil.copyfile` · `subprocess.run` |
| 기능 | 주요 진입점은 `notify_failure` · `backup_and_verify`이다. |
