# install.yml

- 경로 — [ansible/roles/etcd/tasks/install.yml](../../../../../../srcs/ansible/roles/etcd/tasks/install.yml)
- 시그니처 — etcd 서비스 계정 준비, etcd 설치와 저장 디렉터리 준비, etcd 배포 파일 내려받기와 SHA256 검사
- 파라미터 — `etcd_user`, `etcd_data_dir`, `etcd_install_dir`, `etcd_cache_dir`, `etcd_config_dir`, `etcd_download_url`, `etcd_version`, `etcd_download_checksum` 외
- 호출 — 다른 플레이북 또는 역할 직접 호출 없음
- 기능 — etcd 서비스 계정 준비
