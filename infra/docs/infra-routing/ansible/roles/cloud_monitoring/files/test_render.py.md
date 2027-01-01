# test_render.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_monitoring/files/test_render.py](../../../../../../srcs/ansible/roles/cloud_monitoring/files/test_render.py) |
| 시그니처 | `def job()`, `class CloudMonitoringTest(unittest.TestCase)`, `def CloudMonitoringTest.setUp(self)`, `def CloudMonitoringTest.resources(self, jobs)`, `def CloudMonitoringTest.test_cloud_only(self)`, `def CloudMonitoringTest.test_refuse_wrong_storage(self)`, `def CloudMonitoringTest.test_reject_invalid_targets(self)`, `def CloudMonitoringTest.test_configuration_change_rolls_only_prometheus(self)` |
| 파라미터 | self, jobs |
| 호출 | unittest.main, Environment, yaml.safe_load, job, render.stack, CloudMonitoringTest.resources |
| 기능 | 서버 수, VM 설정 분리, 사설 주소, 스토리지와 재실행 시 변경 범위를 오프라인으로 검사한다. |
