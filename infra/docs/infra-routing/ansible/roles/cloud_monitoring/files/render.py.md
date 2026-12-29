# render.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_monitoring/files/render.py](../../../../../../srcs/ansible/roles/cloud_monitoring/files/render.py) |
| 시그니처 | `def components(name)`, `def check_storage(storage, claim)`, `def check_targets(jobs)`, `def config_map(name, data)`, `def dashboards()`, `def deployment(base, configs)`, `def stack(storage, jobs)` |
| 파라미터 | name, storage, claim, jobs, data, base, configs |
| 호출 | yaml.safe_load_all, yaml.safe_dump, ipaddress.IPv4Address, check_storage, check_targets, components, dashboards, deployment, config_map, stack |
| 기능 | 승인된 gp3 출력과 수집 대상을 검사하고 공통 매니페스트에서 클라우드용 대시보드, 배포와 서비스 목록을 생성한다. |
