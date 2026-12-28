# LLM 시험 질문

쇼핑몰 질문을 LLM이 바르게 해석하는지 채점하는 질문과 정답이다. 정답은 `libs/llm/interpretation.schema.json`(interpretation.v1) 형식이다.

| 파일 | 용도 | 질문 수 |
|---|---|---|
| `model_selection.json` | 모델 고르기 | 상황·조건·이어 가기·비교 각 10개 |

모델 고르기용 질문은 추가 학습의 학습 데이터에 넣지 않는다.

## 1. 질문 항목

- `kind`: `situation`(상황), `filter`(조건), `follow_up`(이어 가기), `compare`(비교)
- `previous_question`: 이어 가기와 비교에서 바로 앞에 한 질문. 모델에 함께 준다.
- `expected`: 정답 해석
- `required`, `optional`: 상황 질문에서 꼭 들어갈 분류와 들어가도 되는 분류. 둘 다 비면 쇼핑몰이 다룰 수 없는 질문이다. `ml/llm/SCORING.md`의 채점 입력에 그대로 넣는다.
- `compare_by`: 비교 기준. 해석 형식에 담을 칸이 없어 참고로만 둔다.
- `source`: `llm_draft`(LLM 초안 그대로), `llm_draft_edited`(초안을 사람이 고침), `human`(사람이 씀)
- `human_checked`: 사람이 질문과 정답을 확인했는지

## 2. 정답을 정한 기준

- 상황 질문은 `expected.categories`와 똑같지 않아도 된다. `required`와 `optional`로 채점한다.
- 조건, 이어 가기, 비교를 채점하는 코드는 아직 없다. 아래는 그 채점에 쓸 기준이다.
- `changes`에서 서로 다른 조건의 순서는 채점하지 않는다. 같은 조건을 두 번 바꾸면 순서도 맞아야 한다. 여러 브랜드는 첫 브랜드를 `set`, 다음 브랜드를 `add`로 적는다.
- 숫자와 단위는 말한 그대로 나눈다. "50만원 아래"는 `50`, `만원`이다.
- 되는지만 묻는 속성은 `예`로 적는다. "방수 되는"은 `방수`, `예`이다.
- 상황 질문의 분류는 분류 키(`category_key`)로, `changes`의 분류는 한글 이름(`category_ko`)으로 적는다. `changes`에서는 "폰"처럼 같은 분류나 브랜드를 가리키는 다른 말도 맞는 답이다.
- "이 중에", "여기서"처럼 앞 목록을 가리키면 `previous_results`, 그런 말이 없는 이어 가기는 `previous_query`다.
- 비교는 앞 목록의 상품끼리 견주므로 `previous_results`와 `keep`으로 적는다.
- 없던 조건을 새로 넣거나 값을 바꾸면 `set`, 앞의 값을 남기고 더하면 `add`다.

## 3. 검사

jsonschema를 설치한 환경에서 저장소 루트에서 실행한다. `CSV`는 270개 분류표 `category_groups.csv`의 경로다.

```text
python -B -X utf8 verification/llm-questions/check.py CSV
```

정답 형식, 질문 항목, 분류 이름, 같은 문장을 검사하고 종류별 질문 수를 출력한다. 정답을 모델 응답처럼 넣어 채점했을 때 만점인지도 본다.
