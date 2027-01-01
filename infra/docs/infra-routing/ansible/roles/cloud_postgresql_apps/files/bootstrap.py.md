# bootstrap.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_postgresql_apps/files/bootstrap.py](../../../../../../srcs/ansible/roles/cloud_postgresql_apps/files/bootstrap.py) |
| 시그니처 | `def connect(database)`, `def require(condition, message)`, `def member(cur)`, `def inventory(cur)`, `def create_roles(cur, missing, passwords)`, `def create_database(cur, name)`, `def product_sql(source)`, `def install_shop(cur, ddl)`, `def writer_can_finish(cur)`, `def verify_shop(cur)`, `def prepare(cur, payload)`, `def main(mode, cluster=None)` |
| 파라미터 | mode, cluster, passwords, ddl, database, condition, message, cur, missing, name, source, payload |
| 호출 | psycopg2.connect, encrypt_password, inventory, member, prepare, create_roles, create_database, install_shop, writer_can_finish, verify_shop |
| 기능 | 관리 대상과 주 서버를 확인하고 앱 DB·계정·pgvector를 준비한다. 기존과 신규 DB에 추천 관계 버전의 상태 기록용 열 권한을 보완하고 복제본에서도 권한과 벡터 연산을 검사한다. |

<!-- routing-signature: def main(mode, cluster=...) -->
