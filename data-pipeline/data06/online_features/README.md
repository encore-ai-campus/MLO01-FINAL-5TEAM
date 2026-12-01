# 온라인 피처 읽기 계약

서비스는 `data06`을 Python 경로에 추가한 뒤 `online_features`를 가져온다. 함수에는 `decode_responses=True`로 설정한 `redis.asyncio.Redis` 클라이언트를 넘긴다.

| 함수 | 인자(Redis 제외) | 결과 |
| --- | --- | --- |
| `read_current_session` | 메시지 키 | 현재 세션 ID, 처리 위치, 마지막 통과 시각, 구매 여부. 기록이 없으면 `None`. |
| `read_session_features` | 세션 ID, 사용자 ID, 배치 정의 버전, 현재 재생 시각 | 세션 메타데이터와 최근 본 상품, 30일 구매 이력, 최근 7일 관심 목록, 당일 관심과 날짜별 갱신 리비전, 두 목록의 병합 결과, 사용자 배치 피처. |
| `read_candidate_features` | 상품 ID 목록, 배치 정의 버전 | 상품 ID 문자열별 배치 피처. 없는 상품의 값은 `None`. |
| `is_action_applied` | 처리 위치, 화면 마지막 행동 위치, `pending=False` | 전송 중 행동이 없고 같은 재생 실행·파티션에서 처리 오프셋이 마지막 행동 위치 이상이면 `True`. |

Redis 연결 오류와 시간 초과는 `OnlineFeatureReadError`로 전달한다. 피처의 기준 시각은 `as_of`, 사용 가능 시각은 `available_at`이다. 세션 쓰기와 최근 관심 목록 게시는 `clock:{run_id}` 해시의 `replay_time_utc`를 Redis 작업 안에서 읽는다. 팀 재생 시계가 아직 준비되지 않은 로컬 세션은 `available_at`이 비어 있을 수 있다. 일 배치는 시계 값이 없으면 게시를 실패시키고 기존 목록을 보존한다.

세션 기록과 최근 본 상품 목록은 예측 요청 토픽을 사용하도록 설정한 Redis 반영 경로에서 함께 갱신한다. 늦음·중복은 현재 세션 기록의 처리 위치만 갱신한다.

## 최근 7일 관심 목록 일 배치

품질 검사 통과 후 고정한 정제 Delta 버전으로 `online_features/daily_interest.py`를 Spark에서 실행한다. `--refined-delta`, `--delta-version`, `--run-id`, `--definition-version`, `--cutoff`(UTC 자정)를 넘긴다. 팀에서는 `DATA06_REDIS_SENTINELS`와 `DATA06_REDIS_SENTINEL_MASTER`를 설정하고, 단일 Redis를 쓰는 로컬 시험에서는 `--redis-url`을 사용할 수 있다. 입력 스냅샷에는 요청 구간에 필요한 7일의 정제 재생 기록이 있어야 한다. 첫 재생 전 10월 원본까지 합쳐야 하는 경우에는 공용 정제 입력이 준비된 뒤 일정에 연결한다.

집계 범위는 `[cutoff - 7일, cutoff)`다. 통과한 조회·장바구니 행동으로 상품별 조회 수, 장바구니 담음 여부, 마지막 행동 종류·시각을 계산한다. 최신 20개에, 밖에서 장바구니에 한 번 이상 담았거나 두 번 이상 조회한 상품을 최신순 최대 10개 더한다. 기준 시각에 열려 있던 세션의 몫도 별도로 담는다. 사용자별 값은 `feat:user:{user_id}:interest7d`에 8일 TTL로 저장하고, 게시를 완료한 판본만 읽는다.

Redis 반영 작업은 로그인 사용자의 통과 행동을 `feat:user:{user_id}:interest_day:{UTC 날짜}`에 기록한다. 실행·행동 토픽 파티션별 오프셋으로 재처리를 거르고, 날짜별 리비전을 올린다. 날짜별 저장 기간은 `DATA06_INTEREST_DAY_TTL_SECONDS`로 설정한다. 기본값 25,920초는 10배속에서 재생 사흘분이다. 하루에 새 상품 500개까지 저장하며, 16개를 넘는 세션은 종료된 것부터 합친다. 열린 세션을 합치지 않으며 한계 초과는 Redis 로그에 남긴다.

병합 결과 `interest_products`에서 상품마다 `current_session`과 `previous_sessions`가 따로 나온다. 조회 수는 더하고 장바구니 여부는 OR로 합치며, 마지막 행동은 시각·파티션·오프셋을 비교한다. 요청 세션 ID를 기준으로 나누므로 자정을 넘겨도 중복으로 세지 않는다. 당일 일 배치가 늦으면 전날 실시간분도 포함하며, 배치에 이미 포함된 날은 중복 합산하지 않는다. 병합 후 개수 제한은 두지 않는다. 추천 로그에 남길 날짜별 리비전은 `today_interest.revisions`에서 읽는다. 비로그인 요청은 세션 피처를 읽을 수 있으며 사용자별 관심 이력은 비어 있다. 학습 쪽도 `online_features.interest.split_interest`를 재사용할 수 있다.
