# 홈 추천 이유 문장 일 배치

[문장 준비 함수](daily_reasons.py)는 재생 날짜 마감 한 건의 근거를 확인하고, 공용 근거 검사를 통과한 문장만 전달 대상으로 돌려준다. [검수 함수](daily_verification.py)는 저장 결과와 실제 선택 기록을 대조한다. 두 모듈은 모델 서버, Airflow, Redis에 직접 접속하지 않는다.

## 마감과 입력

1. 호출자는 [재생 일 마감](../../mlops/replay_daily.py)에서 확인한 실행 ID와 UTC 날짜 경계, 같은 실행에서 공개가 확인된 [행동 통계 판](../../data-pipeline/data08/behavior.md)의 `summary.json` 원문을 준비한다. 집계 파일만으로는 어느 실행인지, 언제 공개됐는지 확인할 수 없다.
2. `Day.from_summary`는 `version`과 `cutoff_utc`를 읽고 재생 날짜 경계와 대조한다. 날짜는 UTC 자정이다. `generation_version`에는 모델 비교 후 고정한 모델·프롬프트·출력 형식의 판을 넘긴다. 상황 해석용 추가 학습 어댑터는 이유 생성에 사용하지 않는다.
3. `rows`는 호출자가 정한 이유 종류와 해당 상품의 JSON 원문을 한 쌍씩 담는다. [공용 형식](../../libs/llm/evidence.schema.json)에서 상품 한 건의 정의인 `$defs.product`를 쓴다. 대화 화면의 의도나 목록 크기를 일 배치에 적용하지 않는다. 이유 종류는 `facts[].kind`의 근거 종류와 별개다. 사용자의 이름·식별자나 사용자별 빈칸 값은 모델에 보내지 않는다.

행동 통계 다섯 종류는 조회 후 구매 비율, 함께 구매, 가격 변화, 판매 순위, 조회 순위다. 이 근거들의 판과 마감은 선택한 통계 판과 일치해야 한다. 마감 자체가 같은 이유 문장 판에 쓰이는 집계는 [마감 전 기록](../../data-pipeline/data08/behavior.sql)으로 만든다. 고정 속성의 마감은 `null`이다. 가격을 비롯한 시각이 있는 모든 근거에 대해 마감 이후 값을 거절한다.

## 공용 검사기를 사용한 홈 추천 이유 생성

[홈 추천 이유 처리기](home_reasons.py)는 [공용 검사기](../../libs/llm/reason_check.py)가 설치된 저장소에서 실행한다. 기존 Python과 Draft 2020-12를 지원하는 `jsonschema`가 필요하다. 이 처리기는 새 패키지를 요구하지 않는다. [행동 통계 조회기](../../data-pipeline/data08/read_behavior.py)를 직접 사용하는 환경에서만 해당 조회기의 DuckDB 의존성을 준비한다.

```python
from ml.llm.home_reasons import DailySources, prepare_home_reasons

sources = DailySources(
    behavior=lookup_published_product,
    minimum_ratio=confirmed_minimum_ratio,
    brand_label=confirmed_brand_field,
    category_limit=lookup_category_limit,
)
result = prepare_home_reasons(day, rows, generate=generate_template, sources=sources)
metrics = result.metrics()
approved = result.approved
```

- `metrics()["rejection_counts"]`에 공용 검사의 거절 사유별 건수를 남긴다. 빈 문자열과 공백은 `empty`로 세고 다음 문장을 검사한다. 가격 하락액을 새 가격으로 쓰거나 반복한 문장은 `misused_number`로 제외한다. 공용 검사를 통과해도 허용한 빈칸 한 개를 제외하고 중괄호가 남으면 `invalid_slot`으로 제외한다. 각 문장은 한 번만 센다.
- 생성기 오류나 문자열이 아닌 응답, 잘못된 유니코드, 검사기의 잘못된 반환 형식은 배치를 중단한다. 조회 결과에 `replay_run_id`가 있으면 실행도 대조한다. 이 값이 없는 통계는 호출자가 실행과 공개 이력을 대조해야 한다.
- 입력은 성립을 확인한 상품·이유 후보만 넘긴다. 호출 전 제외한 후보는 생성 건수에 포함되지 않는다. 요청한 이유에 필수 근거가 하나라도 없거나 잘못되면 모델을 부르기 전에 배치 전체를 거절한다. 필요한 설정을 확인할 수 없는 종류는 미리 제외하고 사유를 기록한다.
- 조회 함수 `behavior(day, product_id)`는 해당 실행의 공개된 통계에서 정수 상품 번호로 조회한 [조회 결과](../../data-pipeline/data08/behavior.md)를 반환한다. 마감과 같은 시각의 조회는 이전 판을 선택하므로 실제 공개를 확인한 후 그 시각에 맞게 조회한다. 조회 시각이나 판을 임의로 바꾸지 않는다. 실행 ID와 공개 시각은 호출자가 확인하며, ML은 상품 번호·통계 판·UTC 마감을 대조한다. 같은 상품은 배치 안에서 한 번만 읽는다.
- `generate_template(prompt)`에는 이유 종류, 공용 허용 표현 묶음 `claims`와 `extras`, 사용 가능한 숫자 `numbers`만 전달한다. 사용자 관심 근거가 포함된 상품은 거절한다. 상품 JSON, 사람이나 상품의 식별자, 사용자별 빈칸 값은 이 경로의 생성 인자에 없다. 공용 검사가 `None`을 반환하고 빈칸 검사도 통과한 문장만 저장 후보로 남긴다.
- 배치의 통계와 상품 정보는 개별 사용자의 행동을 증명하지 않는다. 실제 노출 때는 요청에 해당하는 행동·기준 상품과 후보의 관계를 다시 확인해야 한다. 고정 추천의 출처 문자열을 생성 이유로 변환하지 않는다. 이 모듈은 웹 문구를 바꾸거나 사용자별 빈칸을 채우지 않는다.

| 생성 이유 | 필요한 근거와 수치 |
|---|---|
| `viewed_brand` | 호출자가 확인한 `brand_label`과 정확히 일치하는 단위 없는 열거형 고정 속성 하나. 개인화 빈칸은 `{브랜드}`만 한 번까지 허용한다. |
| `viewed_category` | 유효한 상품 `category_key`. 빈칸은 `{카테고리}`만 한 번까지 허용한다. |
| `co_purchase` | 다른 상품과의 양수 동시 구매 세션 수. 자기 자신, 중복 상대, 잘못된 수는 거절한다. 노출 시 해당 상대 상품과의 관계가 맞아야 한다. |
| `view_to_purchase` | 유효한 구매·조회 세션 수, 원본 통계의 비율, 확정된 최소 비율 `Decimal`을 대조한다. 비율의 범위는 0에서 1이다. 원본이 null이면 건수로 대신 계산하지 않는다. 반올림 규칙이 없어 정확히 정수 백분율일 때만 숫자를 허용한다. |
| `low_price` | `category_limit(day, category_key)`가 같은 마감·상품 분류에 대해 반환한 `CategoryLimit(day, category_key, maximum, inclusive)`를 쓴다. 비교 상한은 원래 가격 단위의 양수 `Decimal`, 경계 포함 여부는 명시적 논리값이다. 비교군과 기준은 호출자가 확인한다. |
| `price_drop` | 음수 변화량과 당일 통계의 절대 변화량을 대조한다. 통계 금액을 비율로 읽지 않는다. 단위가 없으면 숫자 없는 문구만 허용한다. |

## 모델 응답과 공용 검사 연결

[채팅 응답 연결](home_chat.py)은 고정한 기본 모델을 사용한다. 배포 판에는 모델 가중치와 작업자 이미지 및 실행 옵션을 식별할 수 있는 값을 전달한다. 모델명, 배포 판, 출력 토큰 한도, 온도, 시스템 지시문, 공용 표현 목록으로 만든 SHA-256이 문장 생성 판이다. 통계 판과 문장 생성 판을 별도로 보관한다.

```python
from ml.llm.daily_reasons import Day
from ml.llm.home_chat import ChatPlan, prepare_chat_reasons

plan = ChatPlan(model, deployment, max_tokens, temperature)
day = Day.from_summary(
    boundary["replay_run_id"], plan.version, summary_json,
    boundary_time_utc=boundary["boundary_time_utc"],
)
result = prepare_chat_reasons(day, rows, plan=plan, sources=sources, complete=complete)
metrics = result.metrics()
approved = result.approved
```

- 위 예시에서 `rows`와 `sources`는 앞 절과 같다. 호출자가 제공하는 `complete(request)`는 OpenAI 호환 Chat Completions 요청 사전을 받아 HTTP 성공 응답 본문 전체를 문자열 원문으로 반환한다. 통신 실패와 HTTP 오류는 예외로 전달한다. 클라이언트 설치, 서버 주소, 인증·타임아웃과 저장은 호출 환경의 책임이다.
- Qwen3용 vLLM 설정에 맞춰 `chat_template_kwargs.enable_thinking=false`를 요청하고 이 옵션을 생성 판에도 포함한다. 요청마다 허용한 이유 종류와 표현·숫자만 JSON으로 전달한다. 개인화 빈칸을 채우거나 상품 번호·사용자 정보를 보내지 않는다. 응답마다 고유한 ID와 동일한 모델명, 한 개의 정상 종료된 답변을 확인한다. 시간 초과·잘림·거부·도구 호출·응답 ID 중복은 재시도 없이 배치 전체를 중단한다.
- `message.content`의 원문을 그대로 기존 공용 검사기에 넘긴다. 빈 문자열과 내용 위반은 해당 문장만 제외하고 탈락 건수에 넣는다. 저장 담당에게는 한 배치가 끝난 뒤 `approved`만 넘긴다. 저장과 조회 대조는 아래 절차를 이용한다.

## 저장 담당이 문장 생성 함수를 받는 경우

저장 담당이 내부에서 `prepare_home_reasons`를 호출하면 위의 `prepare_chat_reasons`를 별도로 실행하지 않는다. 같은 날짜와 생성 판으로 아래 함수를 한 번 만들어 그 배치의 `generate` 인자에 전달한다.

```python
from ml.llm.home_chat import make_chat_generator

generate = make_chat_generator(day, plan=plan, complete=complete)
```

이 함수는 검증된 이유 입력 한 건으로 모델을 호출해 응답 형식과 모델명, 종료 상태, 배치 내 응답 ID 중복을 검사한다. 반환값은 빈칸을 채우기 전 문장이다. 저장 단계에서는 반드시 `prepare_home_reasons`가 공용 근거와 빈칸을 검사한 후 반환하는 `approved`만 사용한다. 배치마다 새 함수를 만들고, 생성이 끝난 뒤 재생 시계에서 공개 시각을 기록한다.

## 일 마감 게시기 연결

재생 일 마감이 공개된 뒤 [publish_day](daily_bridge.py)를 한 번 호출한다. 배치 실행자가 확정한 재생 ID와 UTC 마감 시각, 원본 요약 문자열로 PublishedDay를 만든다. 날짜를 현재 시각으로 추정하지 않는다.

```python
from ml.llm.daily_bridge import DailyCallbacks, PublishedDay, publish_day

record = PublishedDay(replay_run_id, cutoff_utc, summary_json)
callbacks = DailyCallbacks(complete, publish)
receipt = publish_day(record, rows, plan=plan, sources=sources, callbacks=callbacks)
```

- rows는 이유 종류와 상품 자료 쌍의 목록이다. sources는 [DailySources](home_reasons.py)로 같은 마감의 집계와 근거를 제공한다.
- plan은 기본 모델 배포판을 고정한 [ChatPlan](home_chat.py)이다. 상황 해석용 어댑터를 지정하지 않는다. complete(request)는 성공한 대화 응답 본문을 문자열로 반환한다. 전송 실패 시 예외를 전달한다.
- 호출자 측 publish(day, rows, *, sources, generate)는 검증된 문장만 저장하는 기존 게시기를 호출한다. generate와 생성 종료 후 읽을 재생 시계를 게시기에 전달한다. 게시기가 반환한 메타데이터와 published 값을 그대로 돌려준다.
- 배치 로그에 재생 ID, cutoff_utc, source_version, generation_version, available_at, generated, passed, rejected, rejection_counts, pass_rate, published를 남긴다. 같은 판 재시도의 published=false는 기존 결과 재사용이다. 다른 내용으로 같은 판을 덮어쓰지 않는다.
- 예외 발생 시 배치를 성공으로 기록하지 않는다. 반환값 검사만으로 이미 저장된 판이 취소되지는 않는다. 저장 상태와 기존 판의 해시를 확인한 뒤 재시도한다.

실제 연동 검수는 일 경계를 통과한 배치 기록, 공개 전후와 되감기 시점의 동일 상품 화면, 판이 없을 때의 기본 문구로 확인한다. 배치 중 홈 방문별로 개인 추천 칸 표시 시간을 기록한다. 시간 초과, 미표시, 이전 목록만 표시된 경우를 2.5초 초과로 포함해 p95를 구한다.

## 일반 콜백으로 시험하는 경우

아래 예시는 호출자가 이미 준비한 입력과 함수를 연결한다. 두 콜백의 인자는 ML 내부에서 사용하며, 공용 검사기와 저장소의 외부 규격은 각 담당자의 구현에 맞춰 연결한다.

```python
from ml.llm.daily_reasons import Day, prepare_reasons

day = Day.from_summary(
    boundary["replay_run_id"], generation_version, summary_json,
    boundary_time_utc=boundary["boundary_time_utc"],
)
result = prepare_reasons(day, rows, generate=generate, check=check)
metrics = result.metrics()
approved = result.approved
```

- 전체 입력을 먼저 확인한다. 상품·이유 종류가 같은 행의 중복, 상품 안의 중복 근거 ID, 미래 정보, 뒤집힌 수치 범위, 가격·순위 표시값과 수치의 불일치를 거절한다. 형식 파일은 검토한 Git 원본과 Windows 체크아웃의 SHA-256을 각각 대조한다.
- `generate(request)`는 문장 원문을 반환한다. `request`에 마감 정보(`day`), 상품 번호(`product_id`), 이유 종류(`kind`), 상품별 근거 원문(`product_json`)이 있다. `check(request, text)`는 같은 입력과 문장 원문을 받아 공용 검사 결과를 참·거짓으로 반환해야 한다. 입력 밖 이름, 잘못된 숫자, 이유 종류 이탈, 40자 초과는 공용 검사기가 판정한다.
- 명시적인 `True`만 `approved`에 남긴다. `False`는 탈락 건수에 포함한다. 검사 결과 누락·비논리값, 문장 누락, 함수 오류가 있으면 예외가 발생하고 일부 결과를 넘기지 않는다. 실행 실패는 작업자가 기록한다. 생성·검사 호출의 재시도나 저장은 수행하지 않는다.
- `metrics`에는 재생 실행 ID, 마감, 통계 판, 생성 판, 생성·통과·탈락 건수와 통과율이 있다. 통과율은 통과 건수 ÷ 생성 건수다. 생성 0건이면 `None`이다. 문장은 `Sentence`의 상품 번호, 이유 종류, `day.cutoff_utc`, 원문으로 구분한다. 탈락 문장과 고정 문구는 저장 대상에 포함하지 않는다.

## 가격 하락 문장과 공용 검사

가격 하락만 준비할 때는 상품 JSON 원문 목록을 아래 함수에 넘긴다. 공용 검사기가 있는 환경에서만 이 예시를 실행한다.

```python
from libs.llm.reason_check import check_reason_text
from ml.llm.daily_reasons import prepare_price_drops

result = prepare_price_drops(day, products, generate=generate, check_reason_text=check_reason_text)
```

이 경로는 전체 상품의 통계 판과 마감을 확인하고 상품마다 수치형 `price_change`가 하나인지 검사한다. 변화량은 마지막 가격에서 처음 가격을 뺀 값이다. 음수 표시 원문과 수치가 일치해야 하며 누락·중복·상승·동일 가격·불일치가 하나라도 있으면 첫 문장을 만들기 전에 중단한다. 생성 호출자는 공용 `REASONS["price_drop"]`의 허용 표현을 사용한다.

공용 검사에는 하락폭만 양수로 전달한다. 입력의 단위가 원 또는 %일 때만 그 단위를 그대로 사용한다. 가격에서 비율을 계산하거나 통화 단위를 가정하지 않는다. 단위가 비었거나 지원 범위 밖이면 숫자가 없는 문장만 허용한다. 공용 검사의 반환값이 `None`일 때만 승인하고, `misused_number`를 포함한 거절 사유는 탈락 건수에 포함한다. 잘못된 반환 형식은 배치를 중단한다. 기존 `prepare_reasons`의 논리값 콜백에 공용 검사를 직접 넘기지 않는다.

가격 하락 단독 함수는 입력된 근거 원문을 검사한다. 통계 조회값과도 대조해야 하는 일 배치는 위의 `prepare_home_reasons`를 사용한다. 구매 비율이나 비교 가격 기준에는 기본값이 없다.

## 저장 및 화면 검수

| 확인 | 검수 방법 |
|---|---|
| 저장 결과 | 저장 담당이 다시 읽은 한 배치의 판과 원문을 `Sentence`로 대조한다. `verify_saved(result, saved)`는 순서와 무관하게 누락·추가·중복·변경을 확인한다. |
| 재생 시계의 공개 기록 | `verify_replay_selection(receipts, read, selected)`에 검수된 문장과 재생 UTC 공개 시각 `available_at`의 쌍, `HomeRead`, 선택한 원문을 넘긴다. 같은 실행·상품·이유 종류에서 `마감 <= 공개 < 요청 재생 시각`인 가장 최근 마감을 고른다. 공개 정각이나 재생을 되감은 경우에도 이전 유효 판을 확인한다. 유효한 판이 없으면 고정 문구 경로이며 기대값은 `None`이다. |
| 실제 시계의 관측 기록 | 기존 `verify_selection(receipts, read, selected)`은 실제 읽기 가능 시각이 `read.observed_at` 이하이고 집계 마감이 `read.replay_at`보다 앞선 판을 대조한다. 이 경로에 재생 시계의 공개 시각을 넣지 않는다. |
| 홈 표시 시간 | 배치 도중 시작한 방문 원장과 화면 관측을 방문별로 먼저 맞춘다. `home_display`에 총 방문 수, 새 개인화 목록을 표시한 시간 목록(ms), 시간 초과·미표시·이전 목록만 표시한 방문 수를 겹치지 않게 전달한다. 이 세 실패는 모두 2,500ms 초과로 센다. 95% 순번은 전체 방문 수의 95%를 올림한다. 실패의 정확한 시간이 없어 순번의 지연값을 정할 수 없으면 `p95_ms`는 `None`으로 남기고 목표 충족 여부만 판정한다. |

검수 함수는 선택된 판을 비교할 뿐 실제 추천 응답을 만들지 않는다. 기존 [화면](../../web/static/screen_recommendations.js)의 고정 문구를 바꾸지 않는다. 자동 실행, 실제 게시, 사용자별 빈칸 채우기와 고정 문구 표시, 재생 되감기 전후 화면 및 배치 중 p95는 팀 실행 기록이 필요하다.

모델 응답이 시간 초과되면 [마감별 복구 절차](DAY_RECOVERY.md)에 따라 해당 실행과 마감의 게시 상태부터 확인한다. 재개 시 기존 응답과 실제 새 요청을 구분하고 생성·승인·탈락 수는 확정된 판마다 한 번만 센다.

## 팀 일 마감 결과에서 입력 만들기

[from_day_close](replay_input.py)는 [run_daily](../../mlops/replay_daily.py)의 완료 응답과 [행동 집계](../../data-pipeline/data08/behavior.py)의 summary.json 원본을 받아 PublishedDay를 만든다. PYTHONPATH에 data-pipeline을 포함한다.

```python
from ml.llm.replay_input import from_day_close

record = from_day_close(receipt, summary_bytes, approved_summary_sha256, expected_run=replay_run_id)
result = publish_day(record, rows, plan=plan, sources=sources, callbacks=callbacks)
```

- receipt는 단순 알림이 아닌 run_daily 반환 객체다. status가 resumed이고 quality, interest, fallback이 각각 pass, success, success여야 한다. 날짜 day는 boundary_time_utc의 직전 UTC 날짜다. 같은 토픽과 파티션 종료 위치로 공용 경계 ID를 다시 계산한다.
- 완료 증빙 completion_sha256은 행동 집계 요약 해시와 용도가 다르다. 호출자가 같은 재생의 공개된 요약 원문과 별도 확인한 SHA-256을 제공한다. 요약에는 version과 UTC 자정 cutoff_utc가 필요하다. 요약만 보고 공개 여부나 재생 ID를 추측하지 않는다.
- 이 연결은 일 마감 결과를 받는 ML 측 진입점이다. 실제 자동 호출과 요약 전달은 팀 실행기에서 연결한다. [상품 근거 사전 검사와 재실행 판단](REASON_WORKER.md)에 따라 입력·완료 기록과 공개 판이 일치할 때만 이전 결과를 재사용한다.

## 배치 중 홈 화면 방문 대조

[방문 대조 명령](home_visits.py)은 같은 일 배치의 방문 원장과 화면 관측을 별도로 받아 검수한다. 팀 화면 원문을 보존하고 아래 입력에 대응시킨다.

```text
python -B -X utf8 -m ml.llm.home_visits batch.json visits.json observations.json
```

- 세 파일 모두 같은 batch_id와 replay_run_id 문자열을 사용한다. 배치 파일에는 실제 실행 시작과 종료를 UTC 시각 start, end로 적는다.
- 방문 원장의 rows는 visit_id와 started_at을 담은 객체 목록이다. 배치 시작 시각은 포함하고 종료 시각은 제외한다. 재생 시각 대신 실제 방문 시작 시각을 쓴다.
- 화면 관측의 rows에는 visit_id, outcome, elapsed_ms를 담는다. 새 개인 추천 목록이 보이면 shown과 경과 밀리초를 기록한다. 시간 초과 timeout, 미표시 hidden, 이전 목록만 표시 previous_only에는 각각 경과 시간 null을 사용한다. 한 방문은 한 번만 센다.
- 누락·중복·다른 배치·빈 표본은 입력 오류다. 누락을 임의로 시간 초과로 채우지 않는다. 유효한 입력이면 결과의 within_target으로 통과를 판정한다. 명령 종료 코드 0은 집계 성공을 뜻한다. 정확한 지연값이 없는 실패로 p95가 정해지지 않으면 p95_ms는 null이다.

## 시험

저장소 루트에서 [일반 단위 시험](tests/test_daily_reasons.py)을 실행한다. [공용 형식 검수](tests/daily_contract_checks.py)는 [공용 형식 도구](README.md)과 같은 Draft 2020-12 지원 `jsonschema`가 설치된 환경에서 실행한다. [홈 추천 이유 연동 시험](tests/home_reason_checks.py)은 공용 검사기가 필요하다. 상품과 모델 응답은 가상이며, 네트워크와 실제 모델은 사용하지 않는다.

```text
python -B -m unittest -v ml.llm.tests.test_daily_reasons
python -B -m unittest -v ml.llm.tests.daily_contract_checks
python -B -m unittest -v ml.llm.tests.home_reason_checks
python -B -m unittest -v ml.llm.tests.home_batch_checks
python -B -m unittest -v ml.llm.tests.home_chat_checks
python -B -m unittest -v ml.llm.tests.test_daily_bridge
python -B -m unittest -v ml.llm.tests.daily_bridge_checks
python -B -m unittest -v ml.llm.tests.test_home_visits
python -B -m unittest -v ml.llm.tests.test_replay_input
python -B -m unittest -v ml.llm.tests.test_reason_instructions
python -B -m unittest -v ml.llm.tests.test_home_publication
```
