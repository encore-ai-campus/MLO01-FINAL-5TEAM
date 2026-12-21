# 대상 노드와 네트워크 대역 검사

| 항목 | 내용 |
|---|---|
| 경로 | [validate.yml](../../../../../../srcs/ansible/roles/kubernetes/tasks/validate.yml) |
| 시그니처 | 역할 `kubernetes`의 `tasks/validate.yml` |
| 파라미터 | 인벤토리 그룹, `ansible_host`, `expected_hostname`, 파드·Service·예약 CIDR |
| 호출 | `assert`, `set_fact`, `ip -j -4 address show`, Python `ipaddress` |
| 기능 | 전체 설치 대상과 호스트 신원을 확인하고 VM 인터페이스·예약 대역과 겹치는 CIDR을 거부한다. |
