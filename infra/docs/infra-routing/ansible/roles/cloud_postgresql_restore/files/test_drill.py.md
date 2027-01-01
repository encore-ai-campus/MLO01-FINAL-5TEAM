# test_drill.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_postgresql_restore/files/test_drill.py](../../../../../../srcs/ansible/roles/cloud_postgresql_restore/files/test_drill.py) |
| 시그니처 | `def history()`, `class RecoveryTests(unittest.TestCase)`, `def RecoveryTests.test_time_requires_timezone_and_past(self)`, `def RecoveryTests.test_distinguish_immediate_and_earlier_backup(self)`, `def RecoveryTests.test_foreign_or_busy_repository(self)`, `def RecoveryTests.test_space_before_restore(self)`, `def RecoveryTests.test_discard_production_configuration(self)`, `def RecoveryTests.test_hot_standby_parameter_names(self)` |
| 파라미터 | self |
| 호출 | recovery_point, select_backup, restore, configure, control_settings |
| 기능 | 시각과 백업 선별, DB 식별자, 디스크 부족, 운영 설정 제거와 복구 한도를 검증한다. |
