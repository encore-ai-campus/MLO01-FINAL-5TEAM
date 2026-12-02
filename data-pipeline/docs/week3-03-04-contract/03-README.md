# 03 품질 결과 게시 연결 (2026-12-02)

## 변경
- daily_quality_batch.py: --snapshot-id, --publish-bucket, --publication-root 지정 시 검사한 --delta-version을 반드시 함께 지정한다.
- 검사별 Delta 기록 이후 실제 검사 결과(경고는 통과, 위반·오류·누락은 실패)를 publish_audit로 게시한다. 게시 오류는 후속 작업을 허용하지 않는다.
- mlops/quality_publication.py: 감사 Delta 행과 객체 JSON에 delta_version을 기록한다. load_audit에 학습 요청의 delta_version이 있으면 동일해야 한다. 과거 버전 미기록 감사 결과도 거부한다.
- 검사 결과가 빈 목록이면 진행을 허용하지 않는다.

## 범위와 완료 상태
| 항목 | 상태 |
|---|---|
| 최신 Plane #169 본문·댓글 대조 | O |
| Delta 버전 일치·불일치·미기록 단위 시험 | O |
| 전체 하루치 6,395,377행 시간·메모리 | 기존 기록: 120.110초·4.29GiB. 이번에 재측정하지 않음 |
| 팀 Airflow 실제 Task Instance 차단·경고 진행 | X |
| 팀 알림 채널 도착 | X |
| 팀 객체 저장소 publish_audit 종단 시험 | X |
| 공식 분포 기준·정지 시간 대비 T-DQ-04 | X · 기존 기준은 임시값 |

학습 요청 생산자도 delta_version을 전달해야 버전 대조가 적용된다. 이번 수정만으로 팀 통합 완료로 표시하지 않는다. 스냅샷 식별자는 팀이 고정한 원본 스냅샷 ID를 사용한다.

실제 Spark·Soda·Delta 재검증: 정상·경고 진행, 위반·SQL 오류·필수 ID 삭제·교체 차단을 통과했다. 동일 경고 실행 재기록 뒤 검사별 Delta 행 수가 예상과 같음을 확인했다. verification.json 참조. 게시 함수의 객체 저장소 종단 시험과 팀 학습 요청 생산자의 delta_version 전달은 미완료다.

