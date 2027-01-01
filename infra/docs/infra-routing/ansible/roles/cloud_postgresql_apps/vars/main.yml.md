# main.yml

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_postgresql_apps/vars/main.yml](../../../../../../srcs/ansible/roles/cloud_postgresql_apps/vars/main.yml) |
| 시그니처 | `variables` |
| 파라미터 | `app_logins`, `app_vector_package`, `app_vector_version`, `app_sql_root`, `app_ddl`, `app_runner` |
| 호출 | `runuser`, `bootstrap.py`, `postgres.sql`, `catalog.sql`, `conversion_predictions.sql`, `init_product_search.sql` |
| 기능 | 계정 키 목록, 패키지 버전, 원본 DDL과 Patroni Python 실행 경로를 지정한다. |
