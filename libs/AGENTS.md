# 공용 라이브러리 (libs)

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 명령과 규칙을 더한다.

## 1. 구조

- `libs/features/`: 구매 예측과 추천이 함께 쓰는 특성 계산 코드. 구매 행동 순서 계산(`purchase_sequence.py`), 관심 상품 규칙(`recommendation_interest.py`), 12월 카테고리 보정(`product_category.py`), Redis 최근 행동 목록 어댑터(`redis_purchase_inputs.py`).
- `libs/llm/`: LLM과 주고받는 형식 파일과 근거 검사. 대화형 추천의 설명 검사(`evidence_check.py`), 추천 이유 문장 검사(`reason_check.py`), 두 검사가 함께 쓰는 허용 표현 계산(`wording.py`).
- `libs/features/`의 테스트는 없다. 쓰는 쪽의 테스트(`ml/conversion_model/tests` 등)가 검증한다. `libs/llm/`의 테스트는 `libs/tests/`에 있다.

## 2. 명령

- 코드 모양 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ruff_baseline.py check libs`
- 추천 동작 보존 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ml_quality/check.py check`. 이 폴더의 코드가 추천 경로에 쓰이므로 고치면 돌린다.
- 근거 검사 테스트(저장소 루트에서): `python -m pytest libs/tests`

## 3. 이 폴더의 규칙

- 여러 폴더(`ml`, `data-pipeline`, `web/recommendation_api`)가 불러 쓴다. 함수 이름, 인자, 반환 형식을 바꾸면 쓰는 쪽에 영향이 있으므로 멈추고 보고한다.
- 계산만 한다. Redis, PostgreSQL, 파일, 네트워크를 직접 부르지 않는다. 연결 코드는 쓰는 쪽에 둔다.
- 계층 규칙은 이 폴더에 걸지 않는다. 코드 모양 기준만 건다.
