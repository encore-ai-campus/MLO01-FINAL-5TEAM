# 일 마감 실행 이미지

| 항목 | 내용 |
|---|---|
| 경로 | [Dockerfile](../../../../srcs/kubernetes/day-close/Dockerfile) |
| 시그니처 | `seonghyeonjo2/final-project:daily-batch-v1` |
| 파라미터 | Delta 이미지 `team5/data06-delta:0331c73-medallion`, 추가 빌드 컨텍스트 `team-dev`(고정 dev 체크아웃), 현재 폴더의 실행 파일 |
| 호출 | dev의 품질 검사·인기 목록 집계·게시 코드, Soda, Spark와 Delta·S3A 커넥터 |
| 기능 | Kubernetes 파드가 2코어 로컬 Spark로 Silver를 검사·집계하고 S3 API로 결과를 게시할 실행 환경을 만든다. |
