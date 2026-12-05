# 일 마감 Job

| 항목 | 내용 |
|---|---|
| 경로 | [job.yaml](../../../../srcs/kubernetes/day-close/job.yaml) |
| 시그니처 | `batch/v1 Job`, 이름 접두어 `day-close-` |
| 파라미터 | 파드 어노테이션의 실행 ID, UTC 날짜, 완료 기록 경로, 10월 Parquet, 시도·수정 번호. `delta-state`, `delta-storage`, `delta-rustfs-credentials`, `fallback-publisher`, 이미지 다운로드 Secret `team5-dockerhub` |
| 호출 | `/opt/data09/run.py`의 `quality`, `rank`, `publish` |
| 기능 | 품질 검사와 인기 목록 집계를 순서대로 마친 뒤 게시 전용 자격 증명을 사용해 RustFS manifest를 갱신한다. |
