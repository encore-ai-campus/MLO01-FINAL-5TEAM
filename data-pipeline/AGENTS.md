# 데이터 파이프라인

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 명령과 규칙을 더한다.

## 1. 명령

- 코드 모양 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ruff_baseline.py check data-pipeline`
- 테스트(이 폴더에서): `python -m unittest discover -s tests -v`

## 2. 이 폴더의 규칙

- 계산 파일과 연결 파일을 나누는 계층 규칙은 이 폴더에 걸지 않는다. 처리 엔진의 틀을 따른다.
- 실제 원본 데이터와 Parquet 파일은 커밋하지 않는다. 테스트는 작은 표본 데이터로 한다.
- 데이터 계약(스키마)을 바꾸면 그 계약을 쓰는 쪽에 영향이 있으므로 멈추고 보고한다.
