# drill.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_postgresql_restore/files/drill.py](../../../../../../srcs/ansible/roles/cloud_postgresql_restore/files/drill.py) |
| 시그니처 | `def require(condition, message)`, `def recovery_point(value)`, `def select_backup(info, system, target)`, `def run(args, seconds)`, `def restore(base, directory, backup, target)`, `def control_settings(data, system)`, `def configure(base, directory, system, target)`, `def sql(directory, db, query)`, `def verify(directory, target)`, `def exercise(directory, system, target)`, `def main(system, point)` |
| 파라미터 | system, point, condition, message, value, info, target, args, seconds, base, directory, backup, data, db, query |
| 호출 | pgbackrest, pg_ctl, pg_controldata, psql, select_backup, configure, restore, verify, exercise, subprocess.check_output |
| 기능 | 유효 백업과 여유 공간을 확인하고 별도 소켓으로 백업 또는 지정 시점의 데이터·pgvector를 검증한다. 검증 인스턴스를 종료한 뒤 임시 데이터를 정리한다. |
