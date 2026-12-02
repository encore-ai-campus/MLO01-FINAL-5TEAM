# 온라인 피처 읽기 계약

서비스는 `data06`을 Python 경로에 추가한 뒤 `online_features`를 가져온다. 함수에는 `decode_responses=True`인 비동기 Redis 클라이언트 또는 `{0: 재생 연결, 1: 실제 시각 연결}`을 넘긴다. 세 함수에 키워드 `replay_run_id`가 필수다. 실행 ID가 있으면 DB 0, `None`이면 DB 1이다. 빈 문자열과 다른 DB에 고정된 클라이언트는 거부한다. 연결을 만들 때 DB를 고정하고 공유 연결에서 `SELECT`를 하지 않는다. Sentinel도 각각 `master_for(..., db=0)`·`master_for(..., db=1)`로 만든다.

| 함수 | 인자(Redis 제외) | 결과 |
| --- | --- | --- |
| `read_current_session` | 메시지 키, `replay_run_id=` | 현재 세션 ID, 처리 위치, 마지막 통과 시각, 구매 여부. 기록이 없으면 `None`. |
| `read_session_features` | 세션 ID, 사용자 ID, 배치 정의 버전, 기준 시각, `replay_run_id=`, `raw_session_id=` | 기존 피처에 `current_events` 전체 행동, `browser_purchase_history`·`browser_purchases` 추가. 화면은 로그인 여부와 무관하게 raw_session_id를 넘긴다. |
| `read_candidate_features` | 상품 ID 목록, 배치 정의 버전, `replay_run_id=` | 상품 ID 문자열별 배치 피처. 없는 상품의 값은 `None`. |
| `is_action_applied` | 처리 위치, 화면 마지막 행동 위치, `pending=False` | 전송 중 행동이 없고 같은 재생 실행·파티션에서 처리 오프셋이 마지막 행동 위치 이상이면 `True`. |

Redis 연결 오류와 시간 초과는 `OnlineFeatureReadError`로 전달한다. 피처의 기준 시각은 `as_of`, 사용 가능 시각은 `available_at`이다. 세션 쓰기와 최근 관심 목록 게시는 `rec:clock:{run_id}` 해시의 `replay_time_utc`를 Redis 작업 안에서 읽는다. DB 1 실제 시각 행동은 작업 서버의 현재 UTC 시각을 available_at으로 쓴다. 재생은 Redis 재생 시계를 사용한다. 일 배치는 시계 값이 없으면 게시를 실패시키고 기존 목록을 보존한다.

세션 기록과 최근 본 상품·전체 행동은 예측 요청 토픽 설정 여부와 무관하게 갱신한다. 예측 대상 행동은 Kafka 쓰기 확인 후 Redis를 갱신한다. 늦음·중복은 처리 위치만 갱신한다.

## 전체 행동·브라우저 구매 (01 기능 수정)

공개 피처 키는 `rec:feat:`로 통일한다. 내부 작업 상태의 `data06:{run_id}:...`는 별도다.

| 키 | 내용 |
| --- | --- |
| `rec:feat:session:{id}` | 세션 피처·리비전 해시 |
| `rec:feat:session:{id}:actions` | 예측 입력용 조회·장바구니 최대 5개 |
| `rec:feat:session:{id}:recent` | 서로 다른 최근 조회 상품 최대 20개 |
| `rec:feat:session:{id}:events` | 통과한 조회·장바구니·구매 전체 JSON List, 오래된 순, 반복 보존, 개수 제한 없음 |
| `rec:feat:current_session:{message_key}` | 현재 세션·피처 리비전·처리 위치 |
| `rec:feat:user:{user_id}:purchased` | 사용자 구매와 파티션별 반영 위치 |
| `rec:feat:browser:{raw_session_id}:purchased` | 비로그인도 보존하는 브라우저 구매와 파티션별 반영 위치 |

세 List는 세션 해시와 같은 만료 시각을 쓰고 새 세션에서는 이전 세션의 해시·List를 함께 지운다. 전체 행동은 피처와 같은 Lua 쓰기 안에서 갱신된다. 각 항목에 event_id·event_type·product_id·occurred_at, user_id·raw_session_id, sequence·원본 파일/행·행동 파티션/오프셋·session_id를 담는다. 반환 자료를 모델 Event 객체로 바꾸는 것은 서빙 어댑터가 맡는다. 최근 본 상품으로 전체 행동을 대체하지 않는다.

구매 시각은 상품별 큰 값으로 병합한다. 조회는 `(기준 시각−30일, 기준 시각]`이며 정확히 30일 전 구매는 제외한다. 논리 만료와 별도로 키 안전 TTL은 실제 시간 30일이다. 로그인하면 사용자·브라우저 구매의 합집합을, 비로그인은 브라우저 구매를 제외한다. 로그인으로 브라우저 키를 지우지 않는다.

```python
value = await read_session_features(
    clients, session_id, user_id, definition_version, as_of,
    replay_run_id=run_id, raw_session_id=browser_id,
)
current_events = value['current_events']
user_purchases = (value['purchase_history'] or {}).get('items', {})
browser_purchases = value['browser_purchases']
```

쓰기·조회 코드를 같이 전환하고 새 재생 실행·초기 적재를 사용한다. 기존 `feat:` 키를 이중으로 읽거나 쓰지 않는다. 전체 행동은 새 값이므로 예전 완료 위치만 이어 쓰지 않는다. 전체 팀 복구 확인은 별도다.

## 최근 7일 관심 목록 일 배치

품질 검사 통과 후 고정한 정제 Delta 버전으로 `online_features/daily_interest.py`를 Spark에서 실행한다. `--refined-delta`, `--delta-version`, `--run-id`, `--definition-version`, `--cutoff`(UTC 자정)를 넘긴다. 팀에서는 `DATA06_REDIS_SENTINELS`와 `DATA06_REDIS_SENTINEL_MASTER`를 설정하고, 단일 Redis를 쓰는 로컬 시험에서는 `--redis-url`을 사용할 수 있다. 입력 스냅샷에는 요청 구간에 필요한 7일의 정제 재생 기록이 있어야 한다. 첫 재생 전 10월 원본까지 합쳐야 하는 경우에는 공용 정제 입력이 준비된 뒤 일정에 연결한다.

집계 범위는 `[cutoff - 7일, cutoff)`다. 통과한 조회·장바구니 행동으로 상품별 조회 수, 장바구니 담음 여부, 마지막 행동 종류·시각을 계산한다. 최신 20개에, 밖에서 장바구니에 한 번 이상 담았거나 두 번 이상 조회한 상품을 최신순 최대 10개 더한다. 기준 시각에 열려 있던 세션의 몫도 별도로 담는다. 사용자별 값은 `rec:feat:user:{user_id}:interest7d`에 8일 TTL로 저장하고, 게시를 완료한 판본만 읽는다.

Redis 반영 작업은 로그인 사용자의 통과 행동을 `rec:feat:user:{user_id}:interest_day:{UTC 날짜}`에 기록한다. 실행·행동 토픽 파티션별 오프셋으로 재처리를 거르고, 날짜별 리비전을 올린다. 날짜별 저장 기간은 `DATA06_INTEREST_DAY_TTL_SECONDS`로 설정한다. 기본값 25,920초는 10배속에서 재생 사흘분이다. 하루에 새 상품 500개까지 저장하며, 16개를 넘는 세션은 종료된 것부터 합친다. 열린 세션을 합치지 않으며 한계 초과는 Redis 로그에 남긴다.

병합 결과 `interest_products`에서 상품마다 `current_session`과 `previous_sessions`가 따로 나온다. 조회 수는 더하고 장바구니 여부는 OR로 합치며, 마지막 행동은 시각·파티션·오프셋을 비교한다. 요청 세션 ID를 기준으로 나누므로 자정을 넘겨도 중복으로 세지 않는다. 당일 일 배치가 늦으면 전날 실시간분도 포함하며, 배치에 이미 포함된 날은 중복 합산하지 않는다. 병합 후 개수 제한은 두지 않는다. 추천 로그에 남길 날짜별 리비전은 `today_interest.revisions`에서 읽는다. 비로그인 요청은 세션 피처를 읽을 수 있으며 사용자별 관심 이력은 비어 있다. 학습 쪽도 `online_features.interest.split_interest`를 재사용할 수 있다.
