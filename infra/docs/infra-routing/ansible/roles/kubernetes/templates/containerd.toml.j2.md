# Kubernetes용 containerd 설정

| 항목 | 내용 |
|---|---|
| 경로 | [containerd.toml.j2](../../../../../../srcs/ansible/roles/kubernetes/templates/containerd.toml.j2) |
| 시그니처 | `containerd` TOML Jinja2 템플릿 |
| 파라미터 | `k8s_containerd_version` |
| 호출 | `prepare.yml`에서 렌더링하고 `containerd config dump`로 검사 |
| 기능 | containerd 버전에 맞는 CRI 설정과 systemd cgroup 드라이버 및 CNI 경로를 지정한다. |
