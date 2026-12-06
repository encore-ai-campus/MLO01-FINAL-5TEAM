# 환경별 인프라 작업 선택

이 브랜치로 바로 배포할 수 있는 대상은 On-Premises VM 12대입니다. 관리 WSL에서 VM에 SSH로 접속해 Ansible을 실행하고, 클러스터가 준비되면 Kubernetes 매니페스트를 적용합니다. [배포 순서와 아키텍처 원본](../README.md)

| 작업 | 실행 위치와 범위 | 진입점 |
|---|---|---|
| On-Premises VM 준비 | 물리 PC의 VMware에서 VM을 준비합니다. 기동 후 호스트명·IP·자원을 인벤토리와 대조합니다. | [VM 준비](vm/README.md) · [운영 인벤토리](../srcs/ansible/inventories/onprem/hosts.yml) |
| VM 전체 또는 서비스별 설치 | 관리 WSL에서 통합 플레이북을 실행하거나 PostgreSQL·Kafka·Redis·Kubernetes 플레이북을 선택합니다. | [전체 배포와 개별 실행](ansible/onprem.md) |
| Kubernetes 앱 배포 | 준비된 클러스터에 앱 Secret, 저장소와 매니페스트를 적용합니다. | [쇼핑몰](kubernetes/serving.md) · [데이터 처리](kubernetes/data-pipeline.md) · [모니터링](kubernetes/monitoring.md) |
| 하이브리드·전체 AWS 구성 | 하이브리드는 재학습 때 학습 EC2와 배스천을 기동하는 설계입니다. 전체 AWS는 별도 배치안입니다. | [설계·비용 안내](../README.md#배치-근거와-비용) |

`srcs/vm/`과 `srcs/terraform/`에는 자리 표시 파일만 있습니다. [인벤토리](../srcs/ansible/inventories/)의 `hybrid/`와 `cloud/`도 대상 호스트가 비어 있습니다. VM 생성이나 AWS 프로비저닝은 현재 Ansible 통합 플레이북의 실행 범위 밖입니다.
