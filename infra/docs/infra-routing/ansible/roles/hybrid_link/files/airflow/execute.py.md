# execute.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/execute.py](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/execute.py) |
| 시그니처 | `<module>`, `def execute(request, base, release)`, `def main()` |
| 파라미터 | `SSH_ORIGINAL_COMMAND`, `request`, `base`, `release` |
| 호출 | `fcntl.flock`, `receive`, `identity`, `execute`, `subprocess.run`, `docker`, `configured_dag`, `send` |
| 기능 | 학습 EC2에서 고정된 이미지의 워커를 네트워크 없이 한 번 실행하고 결과를 반환한다. |
