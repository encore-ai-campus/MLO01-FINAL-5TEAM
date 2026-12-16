# PR141 추가 리뷰 대응

## 수정 범위 (2026-12-02)
- 이전 실행 정리를 bootstrap 전에 수행하고 last_run_id를 먼저 기록. 이후 재생 시작은 seed를 지우지 않음.
- 예측 OFF TTL 기본3600초, CLI로 독립 설정 가능. 열린 세션 리스트 만료 시 커밋 이력으로 재구성.
- 품질 감사는 필수 delta_versions 전체를 map<string,long>으로 기록. 비어 있는 map, bool, 실수, 음수 거부. 학습 요청 전체 map과 비교.
- daily_quality_batch는 silver_behavior 버전 전달. 동일 시도는 최초 커밋 결과로 S3 재게시하며 다른 입력/결과는 거부.
- 일 배치 manifest에 직전 관심 publication 보존. 복구는 직전→현재 순서로 게시하여 previous 포인터·세대 슬롯 복원.
- 배치 게시 시 현재 정의 버전의 유실/퇴출 엔티티 키 제거. Sentinel compose PYTHONPATH에 /opt/data06 추가.
- 웹 연결 검증 문서는 PR153에서 PR141로 이동. 웹 파일은 이 브랜치에서 수정하지 않음.

## 실제 시험
PR149 172ff5193a627d88b06eaf252bcea045ef9b58ee의 steps.py를 별도 로드하여 run_inputs 호출. 정상 품질 감사 허용. map 입력5종 거부, 요청불일치5종 거부. S3 실패→같은시도 재게시 뒤 Delta1행.
실제 Spark bootstrap→RedisReplayStatus._initialize에서 피처8키 유지, 구매·열린세션 존재, 이전 배치 키 제거.
직전/현재 관심 세대+사용자 슬롯3키 삭제·복원 차이0.
실제 361초 공백 시험은 ttl.json의 최종 결과로 확인.

## 남은 검토
quality_publication.py는 공통 코드이므로 조성현 검토 필요. 팀 환경 통합·성능 목표 달성은 별도이며 이 문서가 완료를 대신하지 않는다.

최종 수치: 실제 공백361.019초 뒤 정상 반영, 강제 만료 후3행 복구·누락중복0. Sentinel 주 서버 종료→재접속3.757초, 5키100% 일치·DB0/1 유지. quality_publication 공통코드 검토는 조성현님 확인 전까지 미완료로 남김.


기존 실제 Redis 계약10개 및 복구 단위6개 재실행 통과. map계약1개 통과. 새 커밋 작성자는 vvjeffvv3 및 GitHub noreply 이메일이다. 과거 공유 커밋은 재작성하지 않았다.

