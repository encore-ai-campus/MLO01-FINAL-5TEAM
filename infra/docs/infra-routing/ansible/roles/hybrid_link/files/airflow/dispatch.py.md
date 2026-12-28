# dispatch.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/dispatch.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/dispatch.py) |
| 시그니처 | `<module>`, `def restore(staging, root, task, args, reply, commit)`, `def dispatch(task, args)` |
| 파라미터 | `ML_TRAINING_GIT_COMMIT`, `staging`, `root`, `task`, `args`, `reply`, `commit` |
| 호출 | `input_paths`, `identity`, `digest`, `subprocess.Popen`, `ssh`, `send`, `receive`, `restore` |
| 기능 | 원격 입력을 전달하고 회신한 모델 버전과 비교 증거를 확인해 공유 디스크에 복원한다. |
