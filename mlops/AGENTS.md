# MLOps

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 명령과 규칙을 더한다.

## 1. 명령

- 코드 모양 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ruff_baseline.py check mlops`
- 테스트(저장소 루트에서): `python -B -m unittest discover -s mlops -p "test_*.py"`

## 2. 이 폴더의 규칙

- 계산 파일과 연결 파일을 나누는 계층 규칙은 이 폴더에 걸지 않는다. 처리 엔진의 틀을 따른다.
- 배포, 클러스터 적용, 실제 서비스 호출은 하지 않는다. 설정 파일 작성까지만 한다.
