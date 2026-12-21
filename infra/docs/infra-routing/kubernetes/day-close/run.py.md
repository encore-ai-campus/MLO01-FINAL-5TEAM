# 일 마감 단계 실행

| 항목 | 내용 |
|---|---|
| 경로 | [실행 파일](../../../../srcs/kubernetes/day-close/run.py) |
| 시그니처 | `infra/srcs/kubernetes/day-close/run.py::main(phase)` |
| 파라미터 | 단계 `quality`, `rank`, `publish`와 Job이 전달한 실행 ID·UTC 날짜·완료 기록·October 입력·Silver 루트·시도·수정 번호. 게시에는 RustFS 접속 주소와 버킷을 사용한다. |
| 호출 | 이미지에 포함된 [daily_quality_batch.py](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/data09/daily_quality_batch.py), [fallback_popularity.py](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/data09/fallback_popularity.py), [publish_fallback_popularity.py](https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM/blob/0331c73/data-pipeline/data09/publish_fallback_popularity.py) |
| 기능 | 완료된 재생 범위와 Silver 버전을 확인해 품질 게이트를 적용한다. 실행별 결과와 준비된 목록·체크섬을 공유 볼륨에 저장해 게시 재시도에서 재사용한다. |
