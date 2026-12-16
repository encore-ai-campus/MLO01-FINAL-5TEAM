# 쿠폰 화면 완료 검증 — Plane MLO01T5R-226

2026-12-08에 `dev`의 `6fdc09a4c3d67684e8a8691d72c2883fd788a12b`를 별도 Git 체크아웃으로 받아 T-CPN-01을 재검증했다. **구매 확률의 네 경계와 세션당 1회 표시 조건을 모두 통과했다.** 이 변경은 검증 기록이며 서비스 코드·쿠폰 정책·DB 스키마를 바꾸지 않는다.

## 판정 근거

확률은 보정 후 최종 출력에 시험값을 주입했다. 실제 예측 HTTP → PostgreSQL 저장·선점 → Django 반영 확인·CSRF 검증 → 쿠폰 HTTP → 브라우저 표시 경로를 실행했다. Redis의 판정 세션은 실제 브라우저 행동의 Kafka ACK 위치를 사용한 시험 자료다. 네 경계는 서로 다른 판정 세션으로 실행했다.

| 최종 구매 확률 | 예측 대상 판정 | DB 선점 | 실제 화면 | 결과 |
|---|---|---|---|---|
| `0.09999999999999999` — 10% 바로 아래 | false | 0건 | 미표시 | 통과 |
| `0.1` — 10% | true | 1건 | 표시 | 통과 |
| `0.29999999999999993` — 30% 바로 아래 | true | 1건 | 표시 | 통과 |
| `0.3` — 30% | false | 0건 | 미표시 | 통과 |

‘바로 아래’는 Python `math.nextafter(경계값, 0.0)`을 사용했다. 표시 대상은 `0.10 <= probability < 0.30`이다. 동일 예측 요청을 재전송하면 원래 `prediction_id`와 한 행을 재사용하며, 네 경우 모두 Kafka 발행 확인 후 `published_at`이 기록됐다.

| 세션당 1회 시험 | 관측 결과 |
|---|---|
| 쿠폰 닫기 → 새로고침 | 재표시 0건 |
| 홈 → 상품 목록 → 장바구니 → 뒤로 가기 | 재표시 0건 |
| 같은 브라우저의 두 탭에서 화면 열기 | 표시 탭 1개, 다른 탭은 `prediction_id=null` |
| 새 판정 세션에 적격 예측 8건 동시 요청 | 예측 행 8건, 쿠폰 선점 1건 |
| 위 세션에 쿠폰 조회 8건 동시 요청 | 유효 `prediction_id` 응답 1건, DB `coupon_shown=true` 1건 |

미표시는 배너가 초기 상태에서 숨겨져 있다는 사실만으로 판정하지 않았다. 반영 확인의 `applied`, 쿠폰 조회 HTTP 200 및 `prediction_id=null`, DB 결과를 함께 대조했다. 동시 API 요청 시험과 두 실제 브라우저 탭 시험은 별도 실행이다.

### 화면 증빙

정확히 10%인 경우의 실제 홈 화면이다. 헤더와 쿠폰 영역을 원본 브라우저 캡처에서 잘랐다.

![10%에서 쿠폰 안내 표시](coupon-226-visible.jpg)

구조화된 결과와 검증 대상 8개 소스의 LF 정규화 SHA-256은 [coupon-226-results.json](coupon-226-results.json)에 있다. 개인 PC 경로·인증 값·쿠키·모델 파일·원본 데이터·전체 실행 로그는 포함하지 않는다.

## 재현 절차

### 준비와 확률 제어

1. 위 기준 커밋으로 독립 시험 환경을 준비한다. [웹 실행 안내](README.md)의 Django·추천 API 설정을 사용하고, 기존 마이그레이션과 [예측 테이블·1회 제약](recommendation_api/sql/conversion_predictions.sql)이 준비된 시험 DB, 별도 Redis, Kafka, 유효한 구매 모델 묶음을 연결한다. 지정 재생 시각에 실제 상세 화면을 열 수 있는 시험 상품·카탈로그도 준비한다. API와 웹이 같은 Redis·실행 ID·내부 토큰을 사용하게 한다. 이번 검증은 기존 설치 이미지의 의존성을 재사용했다. 기준 체크아웃의 `web/recommendation_api/`는 API 컨테이너의 `/app`, `web/`는 웹 컨테이너의 `/app`, 저장소 전체는 `/source`에 각각 읽기 전용 마운트했다.
2. 시험 디렉터리를 API의 `/check`에 마운트하고 `control.json`에 `{"probability": 0.1}`을 기록한다. 다음 파일을 `/check/coupon_app.py`로 둔다. 점수와 보정 결과만 제어하고 실제 쿠폰 비교식·저장·선점·소비 함수는 그대로 실행한다.

```python
import json
from pathlib import Path
import numpy as np
from ml.conversion_model.models.logistic import model, bundle_registry

def boundary_probability(*_args, **_kwargs):
    probability = json.loads(Path('/check/control.json').read_text())['probability']
    return np.asarray([probability], dtype=np.float64)

model.score_logistic = boundary_probability
bundle_registry.apply_calibration = boundary_probability
from main import app
```

3. 기존 API 환경변수·인증 파일을 유지하고 `PYTHONPATH=/check:/app:/source:/source/data-pipeline:/source/data-pipeline/data06`으로 설정해 시험 모듈과 기준 체크아웃의 API·ML 소스를 가져오게 한다. API 작업 디렉터리는 `/app`이다. API 진입점만 다음처럼 바꿔 시험 프로세스를 시작한다. Django는 이 시험 API를 바라보게 한다.

```sh
python -m serving_metrics uvicorn coupon_app:app --host 0.0.0.0 --port 8000 --no-access-log
```

원래 로지스틱 점수만 고정하면 보정 함수가 경계값을 바꿀 수 있으므로 **최종 보정 확률도 같은 값으로 제어**한다. 이 모듈은 시험 프로세스에서만 사용하며 운영 이미지의 시작 명령으로 적용하지 않는다.

### 각 경계의 화면 확인

1. 시험 Redis DB 0의 `rec:clock:current`에 `status=operator_paused`, 새 시험 실행 ID, UTC `replay_time_utc`를 준비한다. `rec:redis:recovered`에는 해당 Redis의 실제 `INFO server` 실행 ID, 현재 UTC `checked_at`, 같은 `replay_run_id`를 기록한다.
2. 실제 브라우저로 상품 상세 화면을 열어 `/api/behavior/view/`의 HTTP 200과 Kafka ACK를 받는다. 요청의 `raw_session_id`, 응답의 실행 ID·파티션·오프셋을 기록한다. 쿠폰은 홈·목록·장바구니에서 확인한다.
3. 경계마다 새로운 `session_id=web:<UUID>`와 `event_id=web:<UUID>`를 만든다. 동일 브라우저의 `rec:feat:current_session:<raw_session_id>`에 새 판정 세션 ID, `processed_position=<실행 ID>:<ACK 파티션>:<ACK 오프셋>`, 시계와 같은 `last_accepted_at`, `purchased=0`을 준비한다. 처음 쿠폰을 받은 판정 세션을 다음 경계에 재사용하지 않는다.
4. `control.json`을 해당 경계값으로 바꾸고 아래 형식으로 `/internal/conversion-predictions`에 인증된 POST를 보낸다. 대괄호 자리표시는 1~3에서 만든 실제 시험값으로 대체한다. 시간은 UTC 밀리초 형식으로 맞춘다.

```json
{
  "schema_version": "2",
  "source": "web",
  "replay_run_id": "<시험 실행 ID>",
  "user_id": null,
  "raw_session_id": "<브라우저 요청의 web-UUID>",
  "session_id": "<새 web:UUID>",
  "event_id": "<새 web:UUID>",
  "sequence": 1,
  "event_type": "view",
  "occurred_at": "<시험 시계 UTC 시각>",
  "replay_clock_at": "<동일 시각>",
  "produced_at": "<동일 시각>",
  "input_event_id": "<event_id와 동일>",
  "input_occurred_at": "<occurred_at과 동일>",
  "input_version": "sequence-input-v1",
  "feature_revision": "coupon226:<경계 이름>",
  "inputs": {
    "sequence_actions": 1,
    "same_product_view_run": 1,
    "product_switch_rate": 0.0,
    "returned_to_product": 0,
    "last_pair": "0->0",
    "product_pattern": "A"
  }
}
```

5. 응답의 실제 `purchase_probability`가 주입값과 같은지, `coupon_eligible`이 위 표와 같은지 확인한다. 동일 본문 재전송 시 같은 예측 ID가 반환되는지도 확인한다.
6. 같은 브라우저에서 홈이나 목록을 연다. `GET /api/screen/reflection/`의 `applied` 이후 브라우저가 서명된 확인서·CSRF 토큰으로 `POST /api/screen/coupon/`을 호출하는 것을 확인한다. 표시 대상은 안내 배너가 보이고, 제외 대상은 HTTP 200·`prediction_id=null` 및 배너 미표시여야 한다.
7. 적격 세션에서 닫기·새로고침·목록과 장바구니 이동·뒤로 가기를 수행한다. 별도 적격 판정 세션에서는 같은 브라우저의 두 탭을 함께 열어 표시가 한 탭에만 있는지 확인한다.

최신 코드의 구매 마커는 실행별 `purchase_marker(raw_session_id, replay_run_id)` 키에 `{run_id, partition, offset}` JSON을 저장한다. 본 경계 시험은 구매 전 세션을 사용한다. 이전 형식의 문자열 `"1"`을 넣거나 마커 TTL만으로 새 세션을 판정하지 않는다.

### 동시 선점·조회 확인

쿠폰이 아직 없는 새 판정 세션에 확률 `0.2`를 사용한다. 서로 다른 이벤트 ID와 순번 1~8의 예측 POST를 8개 동시에 보내 모두 `ok`와 `coupon_eligible=true`인지 확인한다. 그다음 같은 세션에 `/internal/screen/coupon` POST를 8개 동시에 보낸다. 요청은 `raw_session_id`, `pending=false`, ACK의 `last_action_position`, 재생 상태·실행 ID·시각, `expected_session_id`, `expected_writer_run_id`를 담는다.

예측은 8행이지만 `coupon_claimed_at IS NOT NULL`은 1행, 쿠폰 조회의 유효 예측 ID 응답은 1개, `coupon_shown IS TRUE`는 1행이어야 한다. 예측 재요청을 제외한 동시 8건은 서로 다른 이벤트여야 실제 선점 경쟁을 검증할 수 있다. 쿠폰 API를 직접 호출한 이 시험은 브라우저의 서명·CSRF 검사를 대신하지 않으며, 해당 검사는 위 실제 화면 시험과 Django 회귀시험에서 확인한다.

## 관련 회귀시험

현재 체크아웃과 기존 의존성·환경변수를 사용해 아래 시험을 실행했다. **180건 통과, 1건 건너뜀, 실패 0건**이다. 건너뛴 1건은 `CONVERSION_TEST_DSN`이 필요한 모델 핫리로드 버전 기록 시험이며 쿠폰의 실제 PostgreSQL 동시 선점·소비 시험은 별도로 실행했다.

| 실행 위치 | 명령 | 결과 |
|---|---|---|
| 저장소 루트 | `node web/tests/screen_recommendations_feedback.test.cjs` | 38 통과 |
| 저장소 루트 | `node web/tests/screen_flow.test.cjs` | 117 통과 |
| `web/` | `python -B manage.py test store.test_screen_reflection --verbosity 2` | 3 통과 |
| `web/recommendation_api/` | `python -B -m unittest -v test_screen_state test_conversion_bundle` | 22 통과, 1 건너뜀 |

API 직접 실행 시 저장소 루트·`web/`·`data-pipeline/`·`data-pipeline/data06/`를 `PYTHONPATH`에 포함한다. Django는 설정을 읽을 수 있는 기존 시험 환경에서 `manage.py test`로 실행한다.

## 확인 범위

이 결과는 Plane MLO01T5R-226에 적힌 네 확률 경계 및 세션당 1회 표시의 완료 근거다. 실제 모델의 예측 정확도나 자연 로그에서 경계값이 발생하는 빈도는 평가하지 않았다. DE 스트리밍 대신 통제된 Redis 시험 상태를 준비했고, 공유 팀 배포 환경은 사용하지 않았다.

기존 소스 사본의 선행 시험과 이번 최신 `dev` 재시험의 건수를 합산하지 않았다. 실행 후 이번 시험에서 시작한 컨테이너 7개를 모두 중지했다. 공유 서비스·데이터·Plane 상태는 변경하지 않았다.
