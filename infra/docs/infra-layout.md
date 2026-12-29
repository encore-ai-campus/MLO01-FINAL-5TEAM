# 환경별 인프라 작업 선택

이 브랜치로 바로 배포할 수 있는 대상은 On-Premises VM 12대입니다. 관리 WSL에서 VM에 SSH로 접속해 Ansible을 실행하고, 클러스터가 준비되면 Kubernetes 매니페스트를 적용합니다. [배포 순서와 아키텍처 원본](../README.md)

| 작업 | 실행 위치와 범위 | 진입점 |
|---|---|---|
| On-Premises VM 준비 | 물리 PC의 VMware에서 VM을 준비합니다. 기동 후 호스트명·IP·자원을 인벤토리와 대조합니다. | [VM 준비](vm/README.md) · [운영 인벤토리](../srcs/ansible/inventories/onprem/hosts.yml) |
| VM 전체 또는 서비스별 설치 | 관리 WSL에서 통합 플레이북을 실행하거나 PostgreSQL·Kafka·Redis·Kubernetes 플레이북을 선택합니다. | [전체 배포와 개별 실행](ansible/onprem.md) |
| Kubernetes 앱 배포 | 준비된 클러스터에 앱 Secret, 저장소와 매니페스트를 적용합니다. | [쇼핑몰](kubernetes/serving.md) · [데이터 처리](kubernetes/data-pipeline.md) · [모니터링](kubernetes/monitoring.md) |
| 하이브리드·전체 AWS 구성 | Terraform으로 공통 network와 cloud·hybrid·bastion을 각각 관리합니다. cloud에 데이터 S3를 나중에 연결할 수 있습니다. | [배포 전 준비·실행 순서](terraform/README.md) · [배치와 비용](terraform/design.md) |

`srcs/vm/`은 자리 표시 상태입니다. AWS 인벤토리는 배스천과 대상 환경을 준비한 뒤 `bash infra.sh inventory --mode cloud` 또는 `--mode hybrid`로 생성합니다. 기존 온프레미스 플레이북은 AWS 리소스를 만들지 않습니다.
