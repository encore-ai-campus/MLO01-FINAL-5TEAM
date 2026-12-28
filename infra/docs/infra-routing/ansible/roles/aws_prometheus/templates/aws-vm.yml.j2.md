# aws-vm.yml.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/aws_prometheus/templates/aws-vm.yml.j2](../../../../../../srcs/ansible/roles/aws_prometheus/templates/aws-vm.yml.j2) |
| 시그니처 | `template` |
| 파라미터 | `aws_monitoring_sd_url`, `aws_monitoring_targets` |
| 호출 | `to_json` |
| 기능 | 하이브리드 HTTP 대상 검색 또는 정적 호스트 목록을 사용해 aws-vm 수집 작업 한 개를 렌더링한다. |
