# install.yml

- 경로 — [ansible/roles/patroni/tasks/install.yml](../../../../../../srcs/ansible/roles/patroni/tasks/install.yml)
- 시그니처 — 런타임 검사에 필요한 사전 상태 확인, 런타임 상위 경로의 링크와 비정규 경로 확인, 런타임 설치 경로가 다른 위치를 가리키지 않는지 확인
- 파라미터 — `patroni_had_database`, `patroni_miniforge_dir`, `patroni_env_dir`, `patroni_runtime_canonical_paths`, `patroni_runtime_requirements`, `patroni_runtime_stats`, `patroni_runtime_record`, `patroni_runtime_identity` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — 전용 Python·Patroni 버전, 고정 의존성 및 `pip check`, 환경 디렉터리 옆 `.ansible-requirements.txt`의 SHA-256을 완료 기록과 함께 확인한다. 기존 DB나 설치 완료 런타임의 검사에 실패하면 자동으로 다시 설치하지 않고 중단한다.
