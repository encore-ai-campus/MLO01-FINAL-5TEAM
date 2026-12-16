# #248 리허설 대체 목록 RustFS 권한 검증

2026-12-09 12:26:50 KST에 운영 클러스터에서 검증했다.

- 대상은 team5-shop-test 버킷의 fallback/rehearsal-20261210/이다.
- Plane 216의 publication-access.json은 재원 님의 사전 검증에서 기존 파이프라인 JCEKS를 사용했음을 보여 준다. 이번 쓰기에는 운영 delta-loader 드라이버에 마운트된 default/delta-rustfs-credentials의 /etc/delta-credentials/rustfs-spark.jceks를 사용했다. 재원 님이 본 게시에서 사용할 IAM 사용자 이름과 실행 환경은 인계에서 아직 확인되지 않았다.
- Hadoop S3A 쓰기 종료 코드는 0이다. 객체 키는 fallback/rehearsal-20261210/_infra_checks/issue248-51922f8f4e334df3840faa9fec5b3501.json이다.
- 운영 backend 파드 backend-7cf7646756-lfcx4와 backend-7cf7646756-vq22s에서 각각 backend-env 자격 증명으로 S3 GetObject를 실행했다. 둘 다 HTTP 200이고 쓰기 당시 SHA-256과 일치했다.
- SHA-256은 0eb7c1b30e1539ca74b9da0b7d6e064719f780a41f8e713026bd877b2a6238b7이다.
- 같은 두 파드에서 공식 fallback/rehearsal-20261210/manifest.json 조회는 404 NoSuchKey였다. 목록 게시 후 manifest·목록·체크섬을 대조하고 API가 선택한 실행 ID와 목록 버전을 기록한다.
- Kubernetes 전 네임스페이스에서 fallback-publisher Secret과 대체 목록 게시 Job은 확인되지 않았다. 위 결과는 기존 JCEKS 경로의 객체 쓰기와 추천 API 계정의 객체 읽기 검증이다.

[Plane 216](https://explore-york-mask-involve.trycloudflare.com/team3/browse/MLO01T5R-216)

## 게시 전용 정책 초안

`infra/srcs/support/rustfs/fallback-publisher-policy.json`은 이번 리허설 접두사에만 목록 조회와 객체 읽기·쓰기를 허용한다. 운영에서 이 정책을 붙일 계정과 실행 환경은 확인 중이다. JCEKS의 자격 증명 식별자를 콘솔에서 확인한 서비스 사용자 이름과 값 출력 없이 대조했으며 이름이 일치하지 않았다. 이 결과로 실제 IAM 사용자 또는 키 소유자를 특정할 수 없다. 재원 님의 실제 게시 계정이 확정되면 정책 연결 후 같은 계정으로 쓰기와 추천 API 읽기를 대조한다.
