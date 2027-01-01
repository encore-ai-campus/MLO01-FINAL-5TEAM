# failback.py

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/cloud_pg_failback/files/failback.py](../../../../../../srcs/ansible/roles/cloud_pg_failback/files/failback.py) |
| 시그니처 | `def read(url)`, `def command(args)`, `def backup_ready(system)`, `def synced(policy)`, `def healthy(cluster, policy)`, `def identity(policy, primary, replica)`, `def probe(policy)`, `def save(data)`, `def switch(policy)`, `def evaluate(policy, now)` |
| 파라미터 | policy, stable, cooldown, members, preferred, url, args, system, cluster, primary, replica, data, now |
| 호출 | read, command, backup_ready, healthy, identity, synced, probe, save, switch, evaluate, fcntl.flock |
| 기능 | 현재 Primary에서만 연속된 복제 상태와 pgBackRest를 점검하고 잠금 안에서 재검사 후 Patroni 계획 전환을 요청한다. |
