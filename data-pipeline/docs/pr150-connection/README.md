# PR150 DE 연결 검증 (2026-12-02)

- PR150 원본 커밋: 27a461d20e59d18b8d3fad5487555645ace02f86
- DE 기준: 1a16c02
- 변경은 격리 연결본에만 적용. PR150 자체나 원격 브랜치는 수정하지 않았다.

## 발견과 수정
PR150 online_session 및 online_features 일부는 feat:로 읽지만 최신 DE는 rec:feat:로 쓴다. 두 파일의 Redis 키 접두어를 rec:feat:로 통일했다. online_features/interest.py는 DE와 동일한 공통 관심 계산과 Lua 코드를 사용했다. 변환기의 event_seq가 None이면 sequence 또는 목록 위치를 쓰게 보완했다.
중요: 이 패키지 함수 시그니처는 PR150 기준이다. replay_run_id가 필수인 PR141 DE 패키지와 파일을 무작정 섞지 말고, 첨부의 PR150 연결본을 세트로 사용한다. DB 선택은 PR150 read_session_inputs의 online_stores[0/1] 경로를 사용했다.

## 실제 연결 결과
DE apply_redis_pipeline → 실제 Redis → PR150 read_session_inputs → PR150 _state/_events → 실제 request_team_candidates를 호출했다.
1004741: 전체 행동1개, 후보100개, float32 100×18, 학습 재구성 대비 차이0.
1004739: 전체 행동2개, 후보100개, float32 100×18, 차이0.
1005160: 전체 행동3개, 후보100개, float32 100×18, 차이0.
처리 리비전 pr150-local:0:0 → :0:1 → :0:2와 마지막 행동이 일치했다. 구 접두어 feat: 키는 0개다.

## 키
- 현재 세션: rec:feat:current_session:web-pr150
- 세션 해시: rec:feat:session:web:pr150-1
- 전체 행동: rec:feat:session:web:pr150-1:events
- 최근 조회/최근5행동: 같은 세션의 :recent / :actions
- 구매: rec:feat:user:web-17:purchased, rec:feat:browser:web-pr150:purchased
- 오늘 관심: rec:feat:user:web-17:interest_day:2019-11-18
조회만 보냈으므로 이번 시험은 구매 제외를 새로 검증한 시험이 아니다.

## 재현
검증 전용 Redis를 사용한다(스크립트가 DB0을 비움). PYTHONPATH의 앞에는 첨부 online_session과 online_features가 있는 경로, 뒤에는 최신 DE/ML 저장소 및 Spark Python 라이브러리를 둔다. mlo-data04-ml-test:local에서 verify_connection.py를 실행했다. Redis 이름 data04-feature-redis, 포트6379, DB0이다.
상품 메타데이터·이웃 관계는 통제된 fixture이고 실제 DE writer/웹 reader/ML 후보·피처 계산은 사용했다. Django→Kafka→Spark 전송, 팀 PostgreSQL, 실제 학습된 LightGBM 최종 순위는 이 시험에 포함하지 않았다.

## O/X
- O: DE 저장키=PR150 읽기키, 전체 행동 순서, 후보100·피처18 학습 재구성과 일치
- O: 세션·사용자·브라우저 키 위치를 명시한 인계
- X(팀): 실제 Django/Kafka/Spark 및 DB·모델 연결, 구매 제외·최종 추천 순위 공동 대조

## GitHub 통합본
feat;#152에서 PR150 및 PR141 코드를 통합하고 수정 연결본을 실제 web 경로에 적용했다. 이 브랜치에서 실제 Redis 연결 시험을 다시 통과했고 웹 온라인 피처 회귀8개도 통과했다. 선행 PR은 유지하며 팀 통합·실제 최종 추천 순위 검증은 별도다.


## PM 소유권 정리
이 폴더는 PR141로 옮긴 검증 자료다. 웹 수정은 오재석님의 PR150에서 반영한다. 전달 기준 커밋 b884bdd. 추가 확인: screen_state.py의 feat:current_session: 접두어와 익명 브라우저 구매 키 rec:feat:browser:{raw_session_id}:purchased 읽기도 PR150에서 수정해야 한다. 이 PR141에는 웹 파일 변경을 넣지 않는다.


## 현재 작업 범위
사용자 지시로 백엔드03·04 멘션 관련 후속 연결 작업은 취소했다. 이 폴더는 PM 요청에 따라 보존한 과거 로컬 검증 기록이다. 웹 코드 수정·백엔드 전달·PR150 반영 작업을 데이터 담당의 남은 작업으로 잡지 않는다. PR153은 닫힌 상태로 유지한다. PR141의 데이터 수정·검증만 진행한다. 이미 dev에 병합됐다는 뜻은 아니다. 공통 quality_publication.py는 조성현님의 리뷰 대기다.

