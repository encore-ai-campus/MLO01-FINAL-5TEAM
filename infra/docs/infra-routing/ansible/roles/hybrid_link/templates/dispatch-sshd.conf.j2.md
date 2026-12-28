# dispatch-sshd.conf.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/templates/dispatch-sshd.conf.j2](../../../../../../srcs/ansible/roles/hybrid_link/templates/dispatch-sshd.conf.j2) |
| 시그니처 | `template` |
| 파라미터 | `inventory_hostname` |
| 호출 | `/usr/local/lib/hybrid-training/execute.py` |
| 기능 | VM에서는 루프백 점프만, EC2에서는 실행 파일 한 개만 허용한다. |
