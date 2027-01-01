# hybrid-training-metrics.service.j2

| 항목 | 내용 |
|---|---|
| 경로 | [ansible/roles/hybrid_link/templates/hybrid-training-metrics.service.j2](../../../../../../srcs/ansible/roles/hybrid_link/templates/hybrid-training-metrics.service.j2) |
| 시그니처 | `template` |
| 파라미터 | `ansible_host`, `hybrid_prometheus_sources` |
| 호출 | `metrics.py`, `join` |
| 기능 | 사설 주소에만 바인딩하고 허용한 출발지에서만 요청을 받도록 워커의 systemd 서비스를 구성한다. |
