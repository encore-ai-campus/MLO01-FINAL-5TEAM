# dispatch.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/dispatch.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/dispatch.py) |
| 시그니처 | `<module>`, `def _training_outputs(context, result, version)`, `def _comparison_outputs(folder, args, result, version)`, `def _check_existing(old, new)`, `def _publish(folder, dest, required)`, `def restore(staging, root, request, reply)`, `def _exchange(ssh, request, paths, staging)`, `def dispatch(task, args)` |
| 파라미터 | `ML_TRAINING_GIT_COMMIT`, `context`, `result`, `version`, `folder`, `args`, `old`, `new`, `dest`, `required`, `staging`, `root`, `request`, `reply`, `ssh`, `paths`, `task` |
| 호출 | `input_paths`, `identity`, `digest`, `_training_outputs`, `_comparison_outputs`, `_check_existing`, `_publish`, `subprocess.Popen`, `ssh`, `_exchange`, `send`, `receive`, `restore` |
| 기능 | 원격 입력을 전달하고 회신한 모델 버전과 비교 증거를 확인해 공유 디스크에 복원한다. |
