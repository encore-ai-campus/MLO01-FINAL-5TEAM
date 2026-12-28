# 모델별 분류 묶음 채점

319번 최초 비교와 321번 추가 학습 후 비교에 같은 [채점 함수](scoring.py)를 쓴다. 한 번에 여러 모델의 응답을 넣으면 모두 같은 정답과 질문 ID로 채점한다. 이 명령은 모델을 호출하지 않는다.

## 입력과 실행

1. [요청 생성과 원문 검사](README.md)에 사용한 공용 스키마와 PM 확정 분류표를 준비한다. `CSV`는 `pm-lee/데이터/카테고리_이름_270/category_groups.csv`의 원본 경로다. 정답과 예측 모두 `category_key` 270개를 그대로 쓴다. 별칭과 표시 이름은 허용하지 않는다.
2. 분류 평가 대상만 아래 ML 입력 형식으로 묶는다. `questions`에는 질문 ID마다 필수 목록 `required`와 추가 허용 목록 `optional`을 넣는다. 필수는 최대 네 개다. 중복 키, 두 목록의 교집합, 미등록 분류는 입력 오류다. 두 목록이 모두 비면 지원 범위 밖 질문이다.
3. `models`의 각 모델 ID 아래에 질문 ID와 응답을 넣는다. 응답은 `message.content` 원문을 JSON 문자열로 담는다. 응답 객체를 먼저 파싱하면 중복 키 등이 사라질 수 있다. 시간 초과·출력 잘림·거절·기타 요청 실패는 각각 `{"failure":"timeout"}`, `{"failure":"truncated"}`, `{"failure":"refused"}`, `{"failure":"failed"}`로 남긴다.
4. 작업 사본 루트에서 `python -B -X utf8 -m ml.llm score CSV`로 실행하고 UTF-8 JSON 한 건을 표준 입력으로 보낸다. 별도 공용 형식 경로가 필요하면 `score SCHEMA CSV`를 쓴다. Python에서는 `score_categories(contract, raw)`에 [Interpretation](generation.py)과 입력 전체의 원문 문자열을 준다.

다음은 가상 예시다. 309번 원문과 선정·학습·최종 평가 문항의 분리, 병합 시점은 실제 비교 전에 따로 확인한다.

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
