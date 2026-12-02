# PR141 시간대 검증 (2026-12-02)

- 시험 SparkSession UTC 명시. Python collect의 로컬 시간대 변환 영향을 피하도록 저장 timestamp는 Spark cast(long) epoch 초로 비교.
- 운영 공통 stream.spark_session은 이미 spark.sql.session.timeZone=UTC. 운영 설정 변경 불필요.
- Spark4.2/Java21 이미지에서 프로세스 TZ=Asia/Seoul, TZ=UTC 각각 실행. 문제의 형식1·2 Spark 시험 모두 통과. 각 실행 전체6개 중5통과, S3 의존1개는 botocore 미설치로 skip. 이 skip을 통과로 집계하지 않음.
- dashboard.py와 verify.py도 connect_redis로 연결. Sentinel 설정이 있으면 Sentinel 우선, 재생 DB0 고정. 로컬 접속 URL은 Sentinel 미설정 때 대체 주소로 사용.
- AST 계약 시험에 두 도구를 추가하여 공통 연결 사용을 검사. 도구의 전체 Kafka 장애·대시보드 시험을 이번에 다시 실행한 것은 아님.
- 기존 로컬/팀 검증 완료 상태는 변경하지 않음.
