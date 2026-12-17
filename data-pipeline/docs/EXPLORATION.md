# 홈 추천 탐색 집계 (데이터 08)

## 입력과 첫 추첨

형식 1·2는 기존 규칙으로 읽는다. 실제 추첨한 홈 상품의 노출과 연결 클릭에만 형식 3과 불리언 `is_exploration=true`를 사용한다. 상품이 원래 10위와 같아도 추첨했다면 표시한다. 수신 코드를 먼저 배포하고 bronze_feedback의 nullable boolean 열이 준비됐는지 확인한 뒤 발행을 켠다. run·model은 활성 실행 설정에서 받는다. 첫 노출 로그에서 알아내려고 기다리면 첫 추첨이 시작되지 않는다.

DB 0의 `rec:bandit:exploration:{run}:{model}`에 JSON을 쓴다. slot은 10이며 items는 상품 ID 문자열별 [고유 노출 수, 클릭된 고유 노출 수]다. 원본 노출 log_id와 클릭 impression_id를 연결한다. 마감 시각 미만의 누적 상태를 매번 교체한다.

첫 실행은 즉시 시작하며 첫 정상 조회가 끝나면 노출이 없어도 다음처럼 저장한다.

```json
{"run":"demo","model":"rec-test","slot":10,"cutoff":"2019-11-01T00:00:01.000000+00:00","items":{}}
```

수신 실패나 조회 실패 시 값을 만들지 않는다. 예외가 발생하면 호출 측에서 오류를 기록하고 재시작한다. 재생 시계와 마감의 차이는 0~120초까지 허용한다. 이전보다 오래된 마감은 거절한다. 누적값이 있는 키를 빈 입력으로 초기화하지 않는다. 정상 빈 키이면 첫 추첨, 키 없음·오류·유효기간 초과 시 원래 추천 유지가 가능하다.

## 실행

data-pipeline에서 Spark 4.2와 Delta, redis 라이브러리가 있는 환경을 사용한다. 격리 시험은 별도 Redis를 127.0.0.1:6379에 띄운 전용 테스트 환경에서만 실행한다.

```sh
PYTHONPATH=data06:data09:. python -m unittest discover -s tests -p 'test_*bandit*.py'
PYTHONPATH=data06:data09:. python -m unittest discover -s tests -p 'test_compare_exploration.py'
PYTHONPATH=data06:data09:. python tests/probe_bandit_redis.py
```

실제 연결 시 호출 예시다. `completed_snapshot()`은 같은 실행의 처리 완료가 확인된 Delta 버전과 UTC 마감 시각을 함께 반환하는 호출 측 함수다. 수신 준비 전이나 읽기 오류를 빈 목록으로 바꾸지 않는다. `replay_clock`은 현재 재생 UTC 시각을 반환한다. DB 0 연결과 Spark 세션은 호출자가 제공한다.

```python
from bandit_counts import delta_rows, demo_snapshots

def fetch():
    version, cutoff = completed_snapshot()
    return delta_rows(spark, path, version=version, run=run, model=model, cutoff=cutoff), cutoff

for result in demo_snapshots(fetch, redis_db0, run=run, model=model, clock=replay_clock):
    print(result, flush=True)
```

집계 시작 간격은 60초다. 적재가 마감 전에 완료된 경우에만 다음 회차에 보인다. 1은 갱신, 0은 기존 값 유지, None은 시각 범위 초과다.

## 실제 화면 대조

새 실행으로 홈 10번째 자리의 첫 탐색 상품을 노출하고 클릭한다. 같은 실행·모델의 마감 전 Kafka 원본 value 전체를 한 줄 한 JSON으로 저장하고 다음 회차의 Redis GET 결과를 JSON으로 저장한다. 두 파일은 로컬에만 둔다.

```sh
python data09/compare_exploration.py capture.jsonl snapshot.json --run demo --model rec-test
```

노출·클릭이 없거나 상품별 Redis 값과 직접 센 값이 다르면 실패한다. 최초 한 쌍만 있다면 해당 상품은 [1, 1]이어야 한다. 위의 격리 시험은 합성 메시지를 사용하므로 실제 화면 검증과 별도로 기록한다.
