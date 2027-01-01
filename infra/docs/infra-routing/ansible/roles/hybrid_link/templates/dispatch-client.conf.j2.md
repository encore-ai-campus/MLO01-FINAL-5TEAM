# dispatch-client.conf.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/templates/dispatch-client.conf.j2](../../../../../../srcs/ansible/roles/hybrid_link/templates/dispatch-client.conf.j2) |
| 시그니처 | `template` |
| 파라미터 | `hostvars` |
| 호출 | `hybrid-vm`, `hybrid-execute` |
| 기능 | 태스크에서 전용 키로 VM을 경유해 열린 터널로만 학습 서버에 접근한다. |
