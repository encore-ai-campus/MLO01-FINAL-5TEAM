# 모델별 분류 묶음 채점

최초 비교와 추가 학습 후 비교에 같은 [채점 함수](scoring.py)를 쓴다. 한 번에 여러 모델의 응답을 넣으면 모두 같은 정답과 질문 ID로 채점한다. 이 명령은 모델을 호출하지 않는다.

## 선정용 40문항 일괄 비교

[비교 명령](comparison.py)은 [선정 문항](../../verification/llm-questions/model_selection.json)을 바이트로 읽는다.
[문항 검사](question_bank.py)는 Git LF 원본과 전체가 CRLF로 변환된 Windows 사본의 SHA-256을 각각 확인한다.
두 경우 모두 입력·정책·채점 결과의 `selection_sha256`은 Git LF 원본의 값이다.
혼합 줄바꿈이나 질문·정답·공백 변경은 거절한다. Python 호출 시에도 파일을 `read_bytes().decode("utf-8")`로 읽는다. 질문을 내보내기 전에 공용 형식, 유형별 10건, 문맥, 정답과 비교 대상을 검사한다.
문항을 별도 위치에 보관한 경우 두 명령 모두 `--bank 파일경로`를 붙인다. 이 경우에도 같은 원본 해시를 검사한다.
다음 명령은 저장소 루트에서 실행한다. 두 번째 명령에는 응답 묶음 한 개를 UTF-8 표준 입력으로 전달한다.

```text
python -B -X utf8 -m ml.llm.comparison inputs CSV
python -B -X utf8 -m ml.llm.comparison score CSV --policy scoring-policy.json --trace trace.json
```

- 첫 출력의 `inputs[질문ID].content`만 질문 입력에 쓴다. `question`과 필요한 경우 `previous_question`만 있다.
  `sha256`은 이 순서로 공백과 ASCII 이스케이프 없이 직렬화한 UTF-8 JSON의 해시다. 실제로 보낸 질문에서 같은 방법으로 구해 기록한다.
- 정책 파일의 `selection_sha256`은 첫 출력과 같아야 한다. `aliases.category`와 `aliases.brand`는 정답의 모든 비어 있지 않은 원문 값을 키로, 인정할 다른 표현을 배열로 둔다.
  예를 들어 `"스마트폰":["폰"]`이다. 추가 표현이 없으면 빈 배열을 둔다. 같은 필드에서 중복 등록은 금지한다.
  `comparison_order`는 비교 질문 ID마다 대칭이면 `any`, 기준과 대상이 정해져 있으면 `ordered`를 지정한다.
  두 경우 모두 비교 대상 자체가 같아야 한다. 조건 변경 순서는 기존 규칙을 유지한다.
- 새 표현으로 보류된 질문은 결과의 `pending`에서 모델과 ID로 찾는다. 원문 대조 후 같은 대상이면 해당 배열에 추가한다.
  다른 정답에 이미 연결된 표현은 오답이다. 별도 오답으로 확인한 표현은 선택 항목 `rejected`의 `category` 또는 `brand` 배열에 넣는다. 두 배열을 모두 제공한다.
  정책을 바꿀 때마다 같은 응답과 시간 원자료로 모든 모델을 함께 다시 채점한다. 보류가 남은 결과로 순위를 정하지 않는다.

### 호출 기록과 표준 입력

시간 원자료 파일에는 공통 `mode`와 `models`를 넣는다. `models[모델ID]`에 실행 전체의 `span`과 요청 순서로 기록한 `events`를 둔다.
아래는 가상 입력 일부다. 각 모델에 40개 ID가 모두 필요하다. `phase`는 실제 실행 조건에 따라 `cold` 또는 `warm`으로 기록한다.
같은 질문은 후보 간 같은 구간으로 비교한다. `call_id`는 전체에서 유일해야 한다.

```json
{"call_id":"example-1","input_sha256":"질문 입력 해시","phase":"warm","span":{"clock":"example","start_ns":10,"end_ns":19}}
```

위 항목은 `events[질문ID]`에 넣는다. 표준 입력은 모델 ID, 질문 ID 순의 객체다. 각 값은 다음처럼 원문 문자열 또는 실패 객체를 `output`에 넣는다.

```json
{"call_id":"example-1","span":{"clock":"example","start_ns":10,"end_ns":19},"output":{"failure":"timeout"}}
```

[시간 검사](timing.py)는 독립적인 호출 기록과 응답의 ID·시계·시작·종료를 대조하고 실행 범위를 확인한다.
`single`은 순차 호출로 요청 순서와 구간 겹침을 검사한다. `group`은 구간이 겹치거나 응답이 역순으로 도착해도 ID로 연결한다.
모든 질문에 실행 전체 시간을 복사하면 중단한다. 원자료 자체의 진위와 실제 작업자 상태는 별도로 검증한다.

기존 2종·3종 비교와 5종 비교를 지원한다. 5종 비교는 같은 GPU 조건에서 구조화 출력을 켜고 같은 40문항에 새로 응답한 200건을 한 번에 넣는다. 4종만 남은 불완전한 묶음은 거절한다. 실행 환경과 모델 버전은 호출자가 별도로 대조한다.

모델마다 상황 분류 10개와 구조 해석 30개를 따로 집계한다. `attributes`는 속성 조건이 있는 문항의 전체 해석 일치율이며 30개에 이미 포함된다.
`json_object`와 `contract_valid`는 전체 40개를 분모로 사용한다. `latency`의 `observed`는 실패 포함 대기 시간, `returned`는 원문이 반환된 요청의 시간이다.
밀리초 기준 중앙값·최근접 순위 p95·최댓값과 시간 초과 수를 전체와 구간별로 제공한다. 관측이 없으면 시간 통계는 `null`이다.
결과에는 정책 전문, 정책·문항·시간 원자료·응답 묶음의 해시가 남는다. 잘못된 입력은 종료 코드 2로 중단한다.

## 입력과 실행

1. [요청 생성과 원문 검사](README.md)에 사용한 공용 스키마와 PM 확정 분류표를 준비한다. `CSV`는 `category_groups.csv`의 원본 경로다. 정답과 예측 모두 `category_key` 270개를 그대로 쓴다. 별칭과 표시 이름은 허용하지 않는다.
2. 분류 평가 대상만 아래 ML 입력 형식으로 묶는다. `questions`에는 질문 ID마다 필수 목록 `required`와 추가 허용 목록 `optional`을 넣는다. 필수는 최대 네 개다. 중복 키, 두 목록의 교집합, 미등록 분류는 입력 오류다. 두 목록이 모두 비면 지원 범위 밖 질문이다.
3. `models`의 각 모델 ID 아래에 질문 ID와 응답을 넣는다. 응답은 `message.content` 원문을 JSON 문자열로 담는다. 응답 객체를 먼저 파싱하면 중복 키 등이 사라질 수 있다. 시간 초과·출력 잘림·거절·기타 요청 실패는 각각 `{"failure":"timeout"}`, `{"failure":"truncated"}`, `{"failure":"refused"}`, `{"failure":"failed"}`로 남긴다.
4. 작업 사본 루트에서 `python -B -X utf8 -m ml.llm score CSV`로 실행하고 UTF-8 JSON 한 건을 표준 입력으로 보낸다. 별도 공용 형식 경로가 필요하면 `score SCHEMA CSV`를 쓴다. Python에서는 `score_categories(contract, raw)`에 [Interpretation](generation.py)과 입력 전체의 원문 문자열을 준다.

다음은 가상 예시다. 확정 원문과 선정·학습·최종 평가 문항의 분리, 병합 시점은 실제 비교 전에 따로 확인한다.

```json
{
  "questions": {
    "q1": {"required": ["accessories.bag", "accessories.wallet"], "optional": []}
  },
  "models": {
    "example": {
      "q1": "{\"schema_version\":\"interpretation.v1\",\"intent\":\"situation\",\"scope\":\"catalog\",\"categories\":[\"accessories.bag\"],\"changes\":[],\"references\":[],\"sort\":\"relevance\"}"
    }
  }
}
```

## 결과 해석

모델마다 분자 `numerator`, 분모 `denominator`와 비율 `value`를 제공한다. 예시처럼 가방과 지갑이 모두 필수인데 가방만 고르면 다음 결과가 나온다.

| 지표 | 분자 | 분모 | 예시 |
|---|---|---|---|
| 묶음 정확도 `group_accuracy` | 질문별 필수 분류 적중 수 합 | 전체 필수 분류 수 합 | 1/2 |
| 정밀도 `precision` | 각 질문의 필수 또는 추가 허용 범위에 든 예측 수 합 | 모든 질문의 예측 분류 수 합 | 1/1 |
| 전체 정답 비율 `exact_match_rate` | 분류 목록을 맞힌 질문 수 | 전체 질문 수 | 0/1 |

필수가 있으면 전부 포함하고 허용 범위를 벗어나지 않아야 질문 정답이다. 허용만 있으면 그중 하나 이상을 고르고 다른 분류를 넣지 않아야 한다. 지원 범위 밖은 유효한 빈 목록만 정답이다. 필수가 없는 두 경우 모두 묶음 정확도의 분자와 분모에서 빠진다. 예측한 분류가 있다면 정밀도에는 포함한다.

ML의 예외 처리 방식은 다음과 같다.

- 입력 파일 해시 불일치, 빈 질문·모델 묶음, 질문 ID 불일치, 잘못된 정답이나 입력 형식은 종료 코드 2로 비교 전체를 중단한다.
- 유효한 묶음을 채점하면 종료 코드 0과 모델별 점수, 실패 사유별 건수 `failures`, 분류표와 생성 형식의 SHA-256을 출력한다. 요청 실패와 원문 검사 위반은 오답으로 남겨 질문 수와 필수 분류 수에 포함한다. 유효한 예측 배열을 얻지 못했으므로 정밀도에 예측 건수를 더하지 않는다. 분모가 0이면 비율은 `null`이다.
- 이 결과는 분류 묶음만 다룬다. 이어 가기·속성 해석, JSON 준수 비율, 응답 시간과 실행 환경은 별도 확인한다.

## 회귀 시험

일반 단위 시험은 `python -B -m unittest discover -s ml/llm/tests -v`로 실행한다. 원본 연동 시험은 [기존 검수 환경](README.md)에서 `ML_CATEGORY_GROUPS`에 확정 CSV 경로를 지정하고 `python -B -m unittest -v ml.llm.tests.scoring_checks`로 실행한다. [가상 사례](tests/scoring_checks.py)는 270개 키 전수, 부분 적중, 허용·지원 범위 밖 문항, 응답 오류와 동일 질문 비교를 확인한다.

## 조건·이어 가기·비교 채점

[구조 비교 함수](selection.py)는 모델을 호출하지 않는다. 실행 환경은 [원문 검사 안내](README.md)와 같다.
확정 분류표와 함께 UTF-8 모델 선정 질문 원본, 모델별 응답 묶음을 준비한다.
질문 파일은 `llm-questions.v1`의 `purpose=model_selection`이며 네 종류가 각 10개다.
학습 입력과 분리하고 모든 모델이 동일한 질문과 직전 문맥을 사용했는지 먼저 확인한다.

```python
from pathlib import Path
from ml.llm.generation import Interpretation
from ml.llm.selection import score_interpretations

contract = Interpretation(catalog_path="category_groups.csv")
questions = Path("model_selection.json").read_bytes().decode("utf-8")
responses = Path("responses.json").read_bytes().decode("utf-8")
report = score_interpretations(contract, questions, responses)
```

응답 묶음 최상위는 모델명, 그 아래는 상황형을 제외한 30개 질문 ID다. 값은 원문 문자열 또는
위 분류 채점과 같은 요청 실패 객체다. 이미 파싱한 응답 객체는 받지 않는다. 상황형 10개는
앞의 분류 채점으로 따로 계산한다. 문항 누락·중복, 직전 질문 누락, 비교 정답에서 서로 다른
대상 두 개 미만이나 잘못된 범위·정렬은 입력 오류로 비교를 멈춘다. 응답 자체가 잘못됐거나
실패했다면 해당 문항은 오답으로 남는다.

- 의도·범위·정렬·분류·참조를 확인한다. 조건은 필드와 속성명으로 묶어 서로 다른 조건의 순서만 무시한다. 같은 조건의 변경 순서, 동작, 연산자, 수치 문자열, 상한, 단위는 유지한다.
- 정책 없이 위 30문항 함수만 실행하면 분류명·브랜드 값만 다르거나 비교 대상의 나열 순서만 다른 경우 `pending`으로 남긴다. 선정 비교에는 위의 정책을 적용하는 40문항 명령을 쓴다. 다른 확실한 오류가 있으면 `mismatched`가 우선한다. `compare_by`는 참고 항목이다.
- 각 모델의 `questions`에는 문항별 상태와 사유, `total`과 `by_kind`에는 전체 및 종류별 `matched`·`mismatched`·`pending` 수와 분모가 남는다. 보류가 한 건이라도 있는 집계의 `accuracy`는 `null`이다. 규칙 확정과 재검수 전에는 해당 점수로 모델 순위를 정하지 않는다.
