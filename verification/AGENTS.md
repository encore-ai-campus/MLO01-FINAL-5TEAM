# 검증·시연 자료 (verification)

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 명령과 규칙을 더한다.

## 1. 구조

- `llm-questions/`: LLM 시험 질문과 정답, 검사 스크립트(`llm-questions/check.py`). 설명은 `llm-questions/README.md`.
- `coupon-bandit/`: 모의 사용자로 쿠폰 정책을 비교한 실험과 결과. 시험은 push 검사에서 돌지 않으므로, 고치면 `coupon-bandit/README.md` 6장의 시험을 직접 돌린다.
- 검증·시연 태스크의 실행 절차는 `verification/<태스크 번호>/plan.json`에 둔다. 형식과 실행 순서는 하네스 문서를 따른다.
- 모의 실험처럼 결과표를 만드는 자료는 주제마다 하위 폴더를 하나 두고, 폴더 안 README에 실행 명령과 결과 위치를 적는다.

## 2. 명령

- 시험 질문 검사(저장소 루트에서): `llm-questions/README.md` 3장의 명령. 질문이나 정답을 고치면 돌린다.
- 검증 절차 파일 검사: `python $HARNESS_HOME/harness/verify_plan_check.py verification/<태스크 번호>/plan.json`

## 3. 이 폴더의 규칙

- 시험 자료와 검증 절차만 둔다. 서비스 코드(`web`, `ml`, `data-pipeline`, `libs`)는 이 폴더를 불러 쓰지 않는다. 모델을 비교하고 학습하는 `ml/llm` 코드가 `llm-questions/`의 질문 파일을 읽는 것은 예외다. 이 폴더의 코드는 서비스 코드를 불러 써도 된다.
- 모델 고르기용과 최종 평가용 질문, 정답은 학습 데이터에 넣지 않는다. 학습 데이터를 만드는 코드는 이 폴더에서 `llm-questions/training.json`만 읽는다.
- 정답이나 채점 기준을 바꾸면 이유를 그 폴더의 README에 적는다. 이미 낸 비교 결과와 수치가 달라지기 때문이다.
- 계층 규칙과 코드 모양 기준은 이 폴더에 걸지 않는다.
