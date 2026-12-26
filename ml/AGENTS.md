# ML

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 명령과 규칙을 더한다.

## 1. 명령

- 코드 모양 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ruff_baseline.py check ml`
- 추천 동작 보존 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ml_quality/check.py check`. 고정 표본의 요청별 추천 목록이 기준과 하나라도 다르거나, 학습 구간이 평가 구간과 겹치면 실패한다. 태스크의 변경 종류가 "품질 변경"이면 이 검사 대신 `python $HARNESS_HOME/harness/ml_quality/check.py report`로 평가 보고서를 만들어 요약에 붙인다. 기준 갱신(`freeze`)은 담당자 승인 뒤에만 한다.
- 테스트(저장소 루트에서): 손댄 하위 폴더의 테스트를 돌린다. 데이터 파이프라인 코드를 불러 쓰므로 환경 변수 `PYTHONPATH=data-pipeline`을 먼저 설정한다.
  - `python -B -m unittest discover -s ml/rec_model/tests`
  - `python -B -m unittest discover -s ml/rec_model/evaluation/tests`
  - `python -B -m unittest discover -s ml/retraining/tests -p "test_*.py"`
  - `python -B -m unittest discover -s ml/conversion_model/tests`

## 2. 이 폴더의 규칙

- 계산 파일과 연결 파일을 나누는 계층 규칙은 이 폴더에 걸지 않는다. 처리 엔진의 틀을 따른다.
- 실제 학습, 모델 등록, 외부 저장소 쓰기는 하지 않는다. 테스트는 합성 자료와 가상 모델로 한다.
- 학습 데이터와 평가 데이터는 시간 순서로 나눈다. 평가 기간의 정보가 학습에 들어가지 않게 한다.
