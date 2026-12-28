# trial-279.yaml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/files/airflow/trial-279.yaml](../../../../../../../srcs/ansible/roles/hybrid_link/files/airflow/trial-279.yaml) |
| 시그니처 | `op/`, JSON Patch `test`, `add` |
| 파라미터 | `op`, `path`, `value`, `--preserve-trial-279` |
| 호출 | `Deployment/airflow`, `trial-279-dag-source`, `trial-279-templates` |
| 기능 | 선택 시 VM에서 사용하던 #279 DAG와 스케줄러 템플릿, 기본·시험 네임스페이스 범위를 유지한다. 기존 볼륨 및 컨테이너 순서가 바뀌면 중단한다. |
