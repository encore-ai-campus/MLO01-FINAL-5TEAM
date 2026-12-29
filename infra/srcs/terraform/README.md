# #430 AWS 인프라

[PostgreSQL 백업 전용 S3 및 #432 인계](../../docs/terraform/pgbackrest.md)

[실행 순서와 검증 항목](../../docs/terraform/README.md) · [설계와 비용](../../docs/terraform/design.md) · [OIDC 공개 경로](../../docs/terraform/oidc.md) · [서비스 IAM과 #432 연동](../../docs/terraform/identity.md)

관리 WSL의 이 폴더에서 `bash infra.sh --help`로 명령을 확인한다. 기본 대상은 `cloud`다. Cloud의 `setup`으로 전용 OIDC 배포를 준비하며, 배스천과 학습 서버, 데이터 S3는 별도 수명 주기로 관리한다. `cloud`는 배스천 포함 12대 배치도의 서비스 11대를 만든다.

모든 Terraform 상태는 이 PC의 `states/<스택>/terraform.tfstate`에 저장한다. 계정과 시험 소유 기록을 포함한 `states/` 전체를 같은 시점에 백업하고 Git에는 올리지 않는다. [복구 지침](../../docs/terraform/README.md#로컬-상태-관리)

**Hybrid 한 대만 준비** · [Hybrid 실행 절차](../../docs/terraform/README.md#hybrid-학습-ec2-한-대)의 입력값을 설정한다. 별도 setup과 S3 버킷은 필요 없다.

~~~bash
# 조회와 미리보기
bash infra.sh doctor --mode hybrid --no-bastion
bash infra.sh up --mode hybrid --no-bastion --preview
~~~

실제 생성은 `bash infra.sh up --mode hybrid --no-bastion`, 종료는 `bash infra.sh down --mode hybrid`로 진행한다. 공통 네트워크가 없으면 NAT Gateway 등도 생성한다. 배스천이나 별도 사설 접속 경로가 없으면 관리 PC에서 학습 EC2에 직접 SSH로 접속할 수 없다.

실제 계정은 `bash infra.sh doctor`로 읽기 전용 점검한다. 후보 조회와 결과 해석은 [점검 가이드](../../docs/terraform/README.md#doctor)를 참고한다.

반복 시험 환경은 [통합 명령](../../docs/terraform/README.md#반복-시험-환경)을 따른다. 먼저 `bash infra.sh up --preview`로 확인한다.

**Cloud 저사양 배포 시험**에서는 `bash infra.sh doctor --size small`과 `bash infra.sh up --size small --preview`로 확인한다. [시험 사양과 종료 절차](../../docs/terraform/README.md#cloud-저사양-배포-시험)를 참고한다. 옵션은 해당 명령에만 적용되며 기본 사양은 그대로다.

오프라인 검증은 `bash test.sh`, `python3 -B -m unittest discover`와 각 환경의 `terraform test`를 사용한다. 테스트는 계정·버킷 없이 실행한다. 로컬 YAML 생성 검증에 PyYAML과 kubectl kustomize가 필요하다. `bash infra.sh plan`은 실제 AWS 조회를 수행한다.
