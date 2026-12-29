# kubernetes/airflow/dags/replay_automation.py

| 항목 | 내용 |
|---|---|
| 경로 | [replay_automation.py](../../../../../srcs/kubernetes/airflow/dags/replay_automation.py) |
| 시그니처 | `def replay_services(*, daily=...)` · `def catalog_mounts(root, writer)` · `def worker(*, daily=..., writer=...)` · `def check_image_release()` · `class TriggerTraining(TriggerDagRunOperator)` · `def TriggerTraining.execute(self, context)` · `def close_day()` · `def refresh_materials()` |
| 파라미터 | `daily` · `root` · `writer` · `self` · `context` |
| 호출 | `DAG` · `TriggerTraining` · `close_day` · `refresh_materials` · `publish` · `ti.xcom_pull` · `check_image_release` · `datetime` · `worker` · `catalog_mounts` · `PurePosixPath` · `path.relative_to` · `writable.relative_to` · `Config` · `ReplaySchedule.from_env` · `boto3.client` · `clock_client` · `k8s.V1Container` · `k8s.V1EnvVar` · `k8s.V1EnvVarSource` · `k8s.V1Pod` · `k8s.V1PodSpec` · `k8s.V1ResourceRequirements` · `k8s.V1SecretKeySelector` · `k8s.V1SecretVolumeSource` · `k8s.V1Volume` · `k8s.V1VolumeMount` · `mounts.append` · `mounts.extend` · `base.env.append` · `volumes.append` · `AirflowSkipException` · `ValueError` · `next_training` · `os.environ.get` · `os.stat` · `replay_services` · `super` · `due_now` · `get_current_context` · `poll_daily` · `str` |
| 기능 | 재생 시각과 일 마감을 확인한다. 목록 자동 생성 설정 시 `refresh_materials`만 자료 폴더의 `_ml`에 쓰고 조회 태스크는 재생 ID와 마감을 대조한 뒤 공통 학습 DAG를 요청한다. |
