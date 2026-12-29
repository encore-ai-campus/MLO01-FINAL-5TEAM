# bootstrap.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_postgresql_apps/files/bootstrap.py](../../../../../../srcs/ansible/roles/cloud_postgresql_apps/files/bootstrap.py) |
| 시그니처 | `def connect(database)`, `def require(condition, message)`, `def member(cur)`, `def inventory(cur)`, `def create_roles(cur, missing, passwords)`, `def create_database(cur, name)`, `def product_sql(source)`, `def install_shop(cur, ddl)`, `def verify_shop(cur)`, `def prepare(cur, payload)`, `def main(mode, cluster=None)` |
| 파라미터 | mode, cluster, passwords, ddl, database, condition, message, cur, missing, name, source, payload |
| 호출 | psycopg2.connect, encrypt_password, inventory, member, prepare, create_roles, create_database, install_shop, verify_shop |
| 기능 | 기존 관리 대상과 주 서버를 확인하고 앱 DB·계정·권한 및 pgvector를 준비한다. 검증 모드에서 복제본의 카탈로그와 벡터 연산을 검사한다. |

<!-- routing-signature: def main(mode, cluster=...) -->
