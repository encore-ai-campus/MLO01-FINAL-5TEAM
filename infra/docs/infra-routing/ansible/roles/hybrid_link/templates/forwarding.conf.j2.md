# forwarding.conf.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/templates/forwarding.conf.j2](../../../../../../srcs/ansible/roles/hybrid_link/templates/forwarding.conf.j2) |
| 시그니처 | `template` |
| 파라미터 | `inventory_hostname`, `hostvars`, `hybrid_dispatch` |
| 호출 | `bool`, `default` |
| 기능 | 셸 접속을 막고 배스천과 학습 서버의 전달 대상을 제한한다. 선택한 경우에만 127.0.0.1:22로 전달할 수 있다. |
