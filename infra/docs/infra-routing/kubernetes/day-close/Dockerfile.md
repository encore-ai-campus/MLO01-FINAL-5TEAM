# 일 마감 실행 이미지

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile](../../../../srcs/kubernetes/day-close/Dockerfile) |
| 시그니처 | `FROM` · `USER` · `RUN` · `COPY` · `ENV` (daily-batch) |
| 파라미터 | Docker Bake의 `spark_runtime`(spark 타깃)과 `team-dev`(검사 대상 커밋의 저장소 루트) |
| 호출 | dev의 품질 검사·인기 목록 집계·게시 코드, Soda, Spark와 Delta·S3A 커넥터 |
| 기능 | Kubernetes 파드가 2코어 로컬 Spark로 Silver를 검사·집계하고 S3 API로 결과를 게시할 실행 환경을 만든다. |

data09 실행 파일 5개와 공통 이미지에 포함된 daily_interest.py의 검증 목록을 /opt/data09/day-close.sha256에 생성한다.
