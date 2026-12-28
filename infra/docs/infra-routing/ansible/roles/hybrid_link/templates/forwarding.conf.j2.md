# forwarding.conf.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/templates/forwarding.conf.j2](../../../../../../srcs/ansible/roles/hybrid_link/templates/forwarding.conf.j2) |
| 시그니처 | `template` |
| 파라미터 | `inventory_hostname`, `hostvars`, `hybrid_dispatch`, `hybrid_monitoring` |
| 호출 | `bool`, `default`, `join`, `sort`, `union` |
| 기능 | 배스천에서 학습 서버의 SSH만 허용하고 학습 서버의 목적지를 원격 실행과 지표 수집 선택에 맞게 제한한다. |
