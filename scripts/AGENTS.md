# 보조 스크립트 (scripts)

작업 전에 공통 규칙 `harness/AGENTS.md`와 팀 맥락 `harness/context.md`를 먼저 읽고 따른다. 이 파일은 그 위에 이 폴더의 명령과 규칙을 더한다.

## 1. 구조

- `lightgbm_artifact.py`: LightGBM 모델 파일을 줄바꿈 변환 없이 저장하고, 나무 위치 정보가 맞는지 확인한다.
- `team_sample_manifest.py`: 구매 예측과 추천이 함께 쓰는 팀 표본 사용자 목록(버전이 있는 파일)을 읽는다.
- 이 폴더의 테스트는 없다. 쓰는 쪽(`ml`, `data-pipeline`)의 테스트가 검증한다.

## 2. 명령

- 코드 모양 검사(저장소 루트에서): `python $HARNESS_HOME/harness/ruff_baseline.py check scripts`

## 3. 이 폴더의 규칙

- 여러 폴더가 불러 쓴다. 함수 이름, 인자, 반환 형식을 바꾸면 쓰는 쪽에 영향이 있으므로 멈추고 보고한다.
- 모델 파일은 바이트 그대로 다룬다(텍스트 모드로 열지 않는다). 줄바꿈이 바뀌면 모델을 읽지 못한다.
- 계층 규칙은 이 폴더에 걸지 않는다. 코드 모양 기준만 건다.
