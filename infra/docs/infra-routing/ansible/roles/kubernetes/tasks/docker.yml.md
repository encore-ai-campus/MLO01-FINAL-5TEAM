# 컨트롤 플레인의 Docker Engine

| 항목 | 내용 |
|---|---|
| 경로 | [docker.yml](../../../../../../srcs/ansible/roles/kubernetes/tasks/docker.yml) |
| 시그니처 | 역할 `kubernetes`의 `tasks/docker.yml` |
| 파라미터 | `prepare.yml`에서 선택한 `controlplane` 호스트 |
| 호출 | APT, `systemd_service`, `docker --host unix:///var/run/docker.sock version` |
| 기능 | Ubuntu 패키지로 Docker Engine과 CLI를 설치하고 로컬 데몬의 응답을 확인한다. |
