# install.yml

- 경로 — [ansible/roles/patroni/tasks/install.yml](../../../../../../srcs/ansible/roles/patroni/tasks/install.yml)
- 시그니처 — 런타임 검사에 필요한 사전 상태 확인, 런타임 상위 경로의 링크와 비정규 경로 확인, 런타임 설치 경로가 다른 위치를 가리키지 않는지 확인
- 파라미터 — `patroni_had_database`, `patroni_miniforge_dir`, `patroni_env_dir`, `patroni_runtime_canonical_paths`, `patroni_runtime_requirements`, `patroni_runtime_stats`, `patroni_runtime_record`, `patroni_runtime_identity` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — 런타임 검사에 필요한 사전 상태 확인
