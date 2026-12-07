# 백업 태스크 이미지

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile](../../../../../srcs/kubernetes/airflow/backup/Dockerfile) |
| 시그니처 | 운영 Airflow 이미지 digest 기반 Linux amd64 이미지 |
| 파라미터 | 시스템 패키지 `openssh-client` |
| 호출 | `apt-get install` |
| 기능 | Airflow 호환 환경에서 SSH를 실행하고 `ubuntu` 사용자로 태스크를 구동한다. |
