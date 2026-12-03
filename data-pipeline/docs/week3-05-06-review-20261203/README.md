# PR158 병합 전 리뷰 2건 반영

2026-12-03 · 이재원 · `feat;#157 → dev`. 최신dev9879ef4를 통합했다. 코드 수정은 data-pipeline만이다. 아래는 기존 VM 실행과 구분한 **새 로컬 회귀 검증**이다.

## 05: 실제 계약 메시지의 피드백 연결

PM 지적대로 노출·클릭에는 session_id가 없다. `link_feedback`에서 이를 제거했다. 클릭→노출은 impression_id와 replay_run_id/source/raw_session_id(null-safe), 노출→예측은 exposure의prediction_id와 replay_run_id/source로 잇는다. 예측request_id,session_id,브라우저가 같아야 한다는 별도 조건을 붙이지 않는다. 시험 메시지의 노출·클릭에서도 session_id를 실제로 뺐다.

회귀5/5 통과: session_id 열 자체가 없는 웹/null-run, null 브라우저, 재생/출처 분리, 다른 브라우저의 노출 거부, 다른 실행/출처의 예측 거부. UTC Spark local2에서 실행했다.

실행 `feedback-nosession-26e1de10`: 실제Kafka에36회ACK(고유12건), Delta 두 번 적재 뒤12행, 노출/클릭8개에session_id0개, 클릭→노출→예측4/4, 누락·중복·교차연결0. 웹실제요청이나VM재시작을 이번에 수행한 결과는 아니다. 기존 VM의 저장 직후 실패/재시작 시험은 종전기록으로 유지한다. 로컬의 새 결과로 기존 VM 실측을 덮어쓰지 않는다.

## 06: 기존 실행 키를 넣은 초기 적재/재생 시작

`verify_data06_recovery_contract.seed_previous_replay`에 이전실행 세션hash/actions/recent/events,현재세션,사용자/브라우저구매,관심payload/현재/직전포인터,내부user/batch,시계등14개키를 넣었다. 기존 전체 검증 코드도 이 함수를 호출하고 첫 서빙 응답에서 poison값과 낡은 키의 부재를 검사한다.

새 로컬실행 `reset-956cccb4`은 실제Spark/Delta/Redis에서 같은함수로14키→새4행Parquet초기적재→생산 RedisReplayStatus.start/close→첫공용피처조회까지 실행했다. 초기적재 후 재생시계를 시작해도 키차이0. 첫조회구매는901만,관심902존재,이전실행poison/브라우저구매없음. `verify_previous_replay_reset.py`를재현용으로추가했다. 전체기존Kafka/Spark판정·장애복구를새로재실행했다고표시하지않는다.

## 이미지와 추가 회귀

초기적재가쓰는 `from delta.tables import DeltaTable`에 필요한 Python SDK가 Dockerfile에 빠져 있었다. JVM Delta4.4.1과 같은 `delta-spark==4.4.1`을 --no-deps로추가해Spark를교체하지않는다. 실제이미지빌드와 이미지안의bootstrap/feedback/Delta/재생시계 import를확인했다. 기존체크포인트11+seed6+저장경로3=20/20도새이미지에서통과했다. 새Spark연결5개와합쳐25개이며 skipped0이다.

## 파일과 범위

- feedback-verification.json,feedback-unit-tests.txt:05새실측/5개로그
- previous-replay-verification.json,reset-unit-tests.txt:06새실측/20개로그
- image-smoke.json:패키지내import
- Git 텍스트 로그는 행말 공백만 제거했다. 원본 도구 로그는 카드 첨부 ZIP에 보존한다.
- experiments/verify_feedback_links_contract.py,verify_previous_replay_reset.py:실제프로브
- data06/verify_data06_recovery_contract.py:전체복구검증에낡은키사례를추가

학습표·관계표·모델·웹·ML·mlops·인프라소스는변경하지않았다. 공용Redis삭제·공용서비스중단·실제웹행동발생·AWS/VPN·운영피크시험은이번에하지않았다. PM댓글은자동게시하지않고카드상태도바꾸지않았다. 기존PR158의이전VM결과및이미확인된다른범위는원래기록대로유지한다.
