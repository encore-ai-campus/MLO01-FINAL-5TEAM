# Cloud PostgreSQL 백업 인계 · #430 → #432

## #432에서 사용할 값

[Cloud 인벤토리 생성기](../../srcs/terraform/scripts/inventory.py)가 `infra/srcs/ansible/inventories/cloud/hosts.generated.json`의 `all.children.cloud.children.postgresql.vars`에 아래 두 값을 넣는다. 실제 생성 후에는 [storage](../../srcs/terraform/environments/storage/pgbackrest.tf)와 [cloud](../../srcs/terraform/environments/cloud/pgbackrest.tf)의 `pgbackrest` 출력에서도 `bucket`, `region`을 조회할 수 있다.

~~~yaml
cloud_pgbackrest_bucket: team5-shop-cloud-pgbackrest
cloud_pgbackrest_region: ap-northeast-2
~~~

- Cloud의 `postgresql-01`, `postgresql-02`, `postgresql-03`에 전용 EC2 인스턴스 프로필 `mlo430-cloud-pgbackrest`를 연결한다. 승격 후에도 같은 저장소를 이용한다. EC2 역할 권한은 호스트 단위이므로 Redis도 있는 01번을 포함해 IMDS에 접근할 수 있는 프로세스를 관리한다.
- #432의 Cloud 템플릿은 현재 위 버킷과 리전, `s3.ap-northeast-2.amazonaws.com`을 직접 지정한다. 위 변수를 연결할 때는 Cloud 분기에서만 사용한다. VM용 `backup_s3_*`를 넘기면 Cloud 사전 검사가 중단된다. [pgBackRest의 임시 자격 증명](https://pgbackrest.org/configuration.html) 설정 `repo1-s3-key-type=auto`와 IMDSv2를 사용한다.
- #430은 인벤토리에 접근 키와 `postgresql_backup_enabled`를 넣지 않는다. #432에서 세 호스트의 활성화 값을 일치시키고 설치, 저장소 경로와 stanza, 백업 주기, 보관과 만료, WAL 아카이빙, 검증과 복원을 담당한다. 새 클러스터가 이전 백업을 덮어쓰거나 만료시키지 않도록 최초 백업 전에 저장소 경로와 복원 대상을 확인한다.

## 생성 및 종료

1. [통합 실행](README.md#반복-시험-환경)의 Cloud `setup` 또는 `up`이 장기 보존용 `storage`에 [백업 버킷](../../srcs/terraform/environments/storage/pgbackrest.json)을 준비한다. 기존 관리 버킷에 백업 출력이 없다면 storage 변경 계획을 먼저 검토한다. 이름 충돌이나 지역·상태 불일치가 있으면 중단한다.
2. 신규 Cloud 생성 시 관리 중인 storage의 출력을 확인해 전용 역할과 프로필을 연결한다. 독립 명령을 쓸 경우 storage를 먼저 준비한다. 기존 프로필 없는 Cloud는 `up`으로 자동 교체하지 않는다. Hybrid와 배스천에는 백업 프로필을 연결하지 않는다.
3. 배스천을 포함해 `up`을 완료하면 인벤토리가 생성된다. #432에서 **세 노드 모두** IMDSv2와 버킷 접근을 확인하고 백업을 활성화한다. 최초 백업과 WAL 전송, 별도 복원 환경의 복구 검증은 #432에서 기록한다.
4. 시험 종료 전 마지막 백업과 WAL 전송을 확인한다. 기본 Cloud `down`은 시험용 EC2와 pgBackRest용 역할·프로필을 정리한다. **루트 EBS와 백업 버킷·객체는 유지**하며 보관료가 발생할 수 있다. 로컬 storage 상태도 보존한다. [선택 삭제](README.md#5-종료와-비용-정리)의 `s3`와 `all`은 백업과 WAL까지 영구 삭제한다.

## 접근 범위

| 대상 | 허용한 S3 작업 |
|---|---|
| 해당 계정의 백업 버킷 | `ListBucket`, `GetBucketLocation`, `ListBucketMultipartUploads` |
| 해당 버킷의 객체 | `GetObject`, `PutObject`, `DeleteObject`, `AbortMultipartUpload`, `ListMultipartUploadParts` |

같은 리전의 [기존 Gateway Endpoint](../../srcs/terraform/environments/network/main.tf)와 프라이빗 라우팅 테이블을 사용한다. 백업용 EC2·추가 엔드포인트·CloudFront 공개 경로는 만들지 않는다. 버킷은 퍼블릭 접근 4종을 차단하고 ACL을 비활성화하며 HTTPS와 SSE-S3 암호화를 적용한다.

버킷에는 `prevent_destroy`와 `force_destroy = false`를 적용한다. 객체 만료는 pgBackRest가 관리한다. 백업 버킷에는 S3 버전 관리나 별도 만료 규칙을 설정하지 않는다. **객체 자체를 삭제하면 S3 이전 버전으로 복구할 수 없다.** [S3 버전 관리 동작](https://docs.aws.amazon.com/AmazonS3/latest/userguide/Versioning.html) · [멀티파트 권한](https://docs.aws.amazon.com/AmazonS3/latest/userguide/mpuoverview.html) · [Gateway Endpoint 적용 범위](https://docs.aws.amazon.com/vpc/latest/privatelink/vpc-endpoints-s3.html)
